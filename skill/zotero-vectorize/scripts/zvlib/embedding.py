"""Local ONNX embeddings that match the plugin's ``local-onnx`` engine.

Follows ``src/engines/provider.ts`` (model presets and input prefixes), ``src/engines/local-onnx.ts`` (model files,
download with mirror fallback, batching) and ``src/workers/onnx-worker.ts`` (tokenization, pooling). It runs the
same quantized ONNX file with the same tokenizer, sequence length and pooling, so its vectors live in the plugin's
embedding space and an index built here can be imported into the plugin.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

import numpy as np

from .hashing import build_model_fingerprint, fnv1a64
from .jsutil import js_trim
from .tokenizer import Tokenizer

ENGINE = "local-onnx"
DEFAULT_MODEL = "Xenova/paraphrase-multilingual-MiniLM-L12-v2"
# The plugin's localMaxSeqLength default and allowed range; it applies to every local model.
DEFAULT_MAX_SEQ_LENGTH = 512
MIN_MAX_SEQ_LENGTH = 64
MAX_MAX_SEQ_LENGTH = 512
# The plugin embeds passages eight at a time per worker and metadata one at a time.
PASSAGE_BATCH_SIZE = 8
DOWNLOAD_TIMEOUT_SECONDS = 30

HUGGINGFACE = "https://huggingface.co"
HF_MIRROR = "https://hf-mirror.com"
MIRRORS = ("huggingface", "hf-mirror")

_SLUG_UNSAFE = re.compile(r'[\\/:*?"<>|]+')
_QWEN_RETRIEVAL_PREFIX = (
    "Instruct: Given a scientific literature search query, retrieve relevant academic documents that answer the query\n"
    "Query: "
)


@dataclass(frozen=True)
class ModelPreset:
    id: str
    dimensions: int
    onnx_file: str
    pooling: str
    max_seq_length: int
    size_label: str
    cross_lingual: bool
    description: str


# The plugin's local-onnx presets (MODEL_PRESETS in src/engines/provider.ts).
MODEL_PRESETS: dict[str, ModelPreset] = {preset.id: preset for preset in [
    ModelPreset("Xenova/paraphrase-multilingual-MiniLM-L12-v2", 384, "onnx/model_quantized.onnx", "mean", 256,
                "~113 MB", True, "Default lightweight model for Chinese and English retrieval."),
    ModelPreset("onnx-community/gte-multilingual-base", 768, "onnx/model_quantized.onnx", "cls", 512,
                "~325 MB", True, "Stronger retrieval model for longer passages and cross-lingual recall."),
    ModelPreset("Xenova/paraphrase-multilingual-mpnet-base-v2", 768, "onnx/model_quantized.onnx", "mean", 256,
                "~266 MB", True, "Higher-capacity sentence model for sentence and abstract semantics."),
    ModelPreset("Xenova/multilingual-e5-small", 384, "onnx/model_quantized.onnx", "mean", 512,
                "~113 MB", True, "Compact E5 model; may favor same-language results in mixed libraries."),
    ModelPreset("Xenova/bge-small-zh-v1.5", 512, "onnx/model_quantized.onnx", "cls", 512,
                "~25 MB", False, "Compact Chinese-specialized model."),
    ModelPreset("Xenova/all-MiniLM-L6-v2", 384, "onnx/model_quantized.onnx", "mean", 256,
                "~23 MB", False, "Ultra-fast English-only model."),
]}

# Where the plugin looks for a model inside a model folder, in order.
MODEL_FILE_CANDIDATES = (
    ("model_quantized.onnx",),
    ("onnx", "model_quantized.onnx"),
    ("model_int8.onnx",),
    ("onnx", "model_int8.onnx"),
    ("model.onnx",),
    ("onnx", "model.onnx"),
)


class ModelNotAvailable(RuntimeError):
    """The model is not installed and may not or could not be downloaded."""


def format_text_for_model(text: str, role: str, model_id: str) -> str:
    """Add the query or passage prefix a model expects (``formatTextForModel``)."""
    clean = js_trim(text or "")
    if not clean:
        return ""
    low = model_id.lower()
    if "e5-" in low:
        prefix = "query: " if role == "query" else "passage: "
        return clean if clean.startswith(prefix) else prefix + clean
    if "nomic-embed" in low:
        prefix = "search_query: " if role == "query" else "search_document: "
        return clean if clean.startswith(prefix) else prefix + clean
    if "qwen3-embedding" in low:
        return _QWEN_RETRIEVAL_PREFIX + clean if role == "query" and not clean.startswith("Instruct:") else clean
    if any(name in low for name in ("bge-small-zh", "bge-base-zh", "bge-large-zh")):
        if role == "query":
            prefix = "为这个句子生成表示以用于检索相关文章："
            return clean if clean.startswith(prefix) else prefix + clean
        return clean
    if any(name in low for name in ("bge-small-en", "bge-base-en", "bge-large-en")):
        if role == "query":
            prefix = "Represent this sentence for searching relevant passages: "
            return clean if clean.startswith(prefix) else prefix + clean
        return clean
    return clean


def pooling_for(model_id: str) -> str:
    preset = MODEL_PRESETS.get(model_id)
    if preset:
        return preset.pooling
    low = model_id.lower()
    return "cls" if any(name in low for name in ("bge-", "gte-multilingual", "arctic-embed")) else "mean"


def model_slug(model_id: str) -> str:
    """Folder name for a model, as the plugin names it (``getModelSlug``)."""
    return _SLUG_UNSAFE.sub("--", model_id)


@dataclass(frozen=True)
class ModelFiles:
    directory: Path
    model: Path
    tokenizer: Path


def find_model_files(directory: Path) -> ModelFiles | None:
    tokenizer = directory / "tokenizer.json"
    if not tokenizer.is_file():
        return None
    for parts in MODEL_FILE_CANDIDATES:
        candidate = directory.joinpath(*parts)
        if candidate.is_file():
            return ModelFiles(directory=directory, model=candidate, tokenizer=tokenizer)
    return None


def default_cache_dir() -> Path:
    configured = os.environ.get("ZOTERO_VECTORIZE_MODEL_CACHE")
    if configured:
        return Path(configured).expanduser()
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "zotero-vectorize" / "models"
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "zotero-vectorize" / "models"


def plugin_model_dir(zotero_data_dir: Path, model_id: str) -> Path:
    """Where the Zotero plugin keeps a downloaded model. The skill only reads from it."""
    return zotero_data_dir / "zotero-vectorize" / "models" / model_slug(model_id)


def offline_requested(flag: bool = False) -> bool:
    values = (os.environ.get("ZOTERO_VECTORIZE_OFFLINE", ""), os.environ.get("HF_HUB_OFFLINE", ""))
    return flag or any(value.strip().lower() in ("1", "true", "yes", "on") for value in values)


@dataclass(frozen=True)
class ResolvedModel:
    model_id: str
    files: ModelFiles
    source: str  # model-dir, env, zotero-plugin, cache or downloaded


def resolve_model(
    model_id: str,
    *,
    model_dir: Path | None = None,
    zotero_data_dir: Path | None = None,
    plugin_custom_dir: Path | None = None,
    allow_download: bool = True,
    download_to_model_dir: bool = False,
    offline: bool = False,
    mirror: str = "huggingface",
    log: Callable[[str], None] | None = None,
) -> ResolvedModel:
    """Find a model's files, downloading them into the cache when allowed.

    An explicit ``model_dir`` (or ``ZOTERO_VECTORIZE_MODEL_DIR``) is the only place used, and nothing is
    downloaded into it unless ``download_to_model_dir`` is set (download_model.py). Otherwise the Zotero plugin's
    copy is reused when it has the model (the folder set in the plugin, ``plugin_custom_dir``, then the plugin's
    own model folder), then the skill's cache, where downloads go. The plugin's folders are only read.
    """
    env_dir = os.environ.get("ZOTERO_VECTORIZE_MODEL_DIR")
    if model_dir is not None or env_dir:
        directory = Path(model_dir if model_dir is not None else env_dir).expanduser()
        files = find_model_files(directory)
        if files:
            return ResolvedModel(model_id, files, "model-dir" if model_dir is not None else "env")
        if not (download_to_model_dir and allow_download) or offline_requested(offline):
            origin = "--model-dir" if model_dir is not None else "$ZOTERO_VECTORIZE_MODEL_DIR"
            raise ModelNotAvailable(
                f"{directory} ({origin}) has no usable model files: it needs tokenizer.json and an ONNX model "
                f"(model_quantized.onnx or model.onnx, possibly under onnx/). Point it at the folder that holds them, "
                f"or download into it with `python scripts/download_model.py --model {model_id} --model-dir "
                f"<folder>`."
            )
        candidates = [(directory, "model-dir")]
        download_dir = directory
    else:
        candidates = []
        if plugin_custom_dir is not None:
            candidates.append((Path(plugin_custom_dir).expanduser(), "zotero-plugin"))
        if zotero_data_dir is not None:
            candidates.append((plugin_model_dir(zotero_data_dir, model_id), "zotero-plugin"))
        download_dir = default_cache_dir() / model_slug(model_id)
        candidates.append((download_dir, "cache"))

    for directory, source in candidates:
        files = find_model_files(directory)
        if files:
            return ResolvedModel(model_id, files, source)

    looked = ", ".join(str(directory) for directory, _ in candidates)
    if not allow_download or offline_requested(offline):
        raise ModelNotAvailable(
            f"The embedding model {model_id} is not installed (looked in: {looked}). Download it once with "
            f"`python scripts/download_model.py --model {model_id}` (add `--mirror hf-mirror` where huggingface.co "
            f"is slow or blocked), or pass --model-dir with a folder holding tokenizer.json and an ONNX model."
        )
    download_model(model_id, download_dir, mirror=mirror, log=log)
    files = find_model_files(download_dir)
    if files is None:  # pragma: no cover - download_model verifies the files
        raise ModelNotAvailable(f"The download of {model_id} did not produce usable model files in {download_dir}")
    return ResolvedModel(model_id, files, "downloaded")


def _roots(mirror: str) -> list[str]:
    if mirror not in MIRRORS:
        raise ValueError(f"mirror must be one of {', '.join(MIRRORS)}")
    roots = [HF_MIRROR, HUGGINGFACE] if mirror == "hf-mirror" else [HUGGINGFACE, HF_MIRROR]
    endpoint = os.environ.get("HF_ENDPOINT", "").strip().rstrip("/")
    if endpoint and endpoint not in roots:
        roots.insert(0, endpoint)
    return roots


def _fetch(url: str, destination: Path, label: str, log: Callable[[str], None]) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "zotero-vectorize-skill"})
    # The timeout applies to the connection and to each read, so a stalled transfer fails after 30 s.
    with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response, destination.open("wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        loaded = 0
        reported = -1
        while True:
            block = response.read(1 << 20)
            if not block:
                break
            out.write(block)
            loaded += len(block)
            if total:
                step = loaded * 10 // total
                if step != reported:
                    reported = step
                    log(f"Downloading {label}: {loaded * 100 // total}% of {total / 1e6:.0f} MB")
    if loaded == 0:
        raise OSError(f"Empty response from {url}")
    if total and loaded != total:  # the connection closed early without an error
        raise OSError(f"Incomplete download from {url}: {loaded} of {total} bytes")


def _download_first(urls: list[str], destination: Path, label: str, log: Callable[[str], None]) -> str:
    errors = []
    for url in urls:
        try:
            _fetch(url, destination, label, log)
            return url
        except (urllib.error.URLError, OSError, ValueError) as error:
            destination.unlink(missing_ok=True)
            errors.append(f"{url}: {error}")
            log(f"Could not download {label} from {url}: {error}")
    raise ModelNotAvailable(f"Could not download {label}: " + "; ".join(errors))


def download_model(
    model_id: str,
    destination: Path,
    *,
    mirror: str = "huggingface",
    log: Callable[[str], None] | None = None,
) -> ModelFiles:
    """Download a model's tokenizer and ONNX file, trying the other host when one fails, as the plugin does.

    Files are staged next to their final names and only moved into place after the model loads.
    """
    log = log or (lambda message: print(message, file=sys.stderr, flush=True))
    existing = find_model_files(destination)
    if existing:
        return existing
    destination.mkdir(parents=True, exist_ok=True)
    roots = _roots(mirror)
    preset = MODEL_PRESETS.get(model_id)
    onnx_file = preset.onnx_file if preset else "onnx/model_quantized.onnx"
    suffix = f".part-{uuid.uuid4().hex}"
    staged: dict[Path, Path] = {}
    try:
        tokenizer = destination / "tokenizer.json"
        if not tokenizer.is_file():
            staged[tokenizer] = tokenizer.with_name(tokenizer.name + suffix)
            _download_first([f"{root}/{model_id}/resolve/main/tokenizer.json" for root in roots],
                            staged[tokenizer], "tokenizer.json", log)
        config = destination / "config.json"
        if not config.is_file():
            try:
                staged[config] = config.with_name(config.name + suffix)
                _download_first([f"{root}/{model_id}/resolve/main/config.json" for root in roots],
                                staged[config], "config.json", log)
            except ModelNotAvailable:
                staged.pop(config, None)  # Optional, as in the plugin.

        quantized = destination / "model_quantized.onnx"
        staged_model = quantized.with_name(quantized.name + suffix)
        used = _download_first(
            [f"{root}/{model_id}/resolve/main/{onnx_file}" for root in roots]
            + [f"{root}/{model_id}/resolve/main/onnx/model.onnx" for root in roots],
            staged_model, f"{model_id} ONNX model", log,
        )
        # Keep a full-precision fallback under its own name.
        final_model = quantized if used.endswith(onnx_file) else destination / "model.onnx"
        staged[final_model] = staged_model

        check_model_files(staged_model, staged.get(tokenizer, tokenizer))
        for final, temporary in staged.items():
            os.replace(temporary, final)
        staged.clear()
    finally:
        for temporary in staged.values():
            temporary.unlink(missing_ok=True)
    files = find_model_files(destination)
    if files is None:
        raise ModelNotAvailable(f"Model files for {model_id} are incomplete in {destination}")
    return files


def files_revision(files: ModelFiles) -> str:
    """The plugin's model revision for a model folder: MD5 of the model file and of tokenizer.json."""
    return f"{_md5(files.model)}:{_md5(files.tokenizer)}"


def _md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def embedding_profile_id(model_id: str, max_seq_length: int, revision: str) -> str:
    """The plugin's id for this embedding space (``resolveEmbeddingProfile`` for local-onnx).

    Two indexes with the same id were embedded with the same model files, sequence length and model, so the
    plugin imports vectors carrying it straight into its active profile.
    """
    settings = json.dumps([ENGINE, model_id, max_seq_length], separators=(",", ":"), ensure_ascii=False)
    return "model-" + fnv1a64(json.dumps([1, settings, revision], separators=(",", ":"), ensure_ascii=False))


def _l2_normalize(rows: np.ndarray) -> np.ndarray:
    """``l2Normalize`` for each row: non-finite values become 0 and a near-zero row is left as it is."""
    rows = np.where(np.isfinite(rows), rows, 0).astype(np.float32)
    sum_sq = np.sum(rows.astype(np.float64) ** 2, axis=1, keepdims=True)
    scale = np.where(sum_sq <= 1e-12, 1.0, 1.0 / np.sqrt(np.maximum(sum_sq, 1e-300)))
    return (rows * scale).astype(np.float32)


class OnnxEmbedder:
    """Embeds text with a local ONNX model, as the plugin's ONNX worker does."""

    engine = ENGINE

    def __init__(self, model_id: str, files: ModelFiles, max_seq_length: int = DEFAULT_MAX_SEQ_LENGTH,
                 revision: str | None = None) -> None:
        if not MIN_MAX_SEQ_LENGTH <= max_seq_length <= MAX_MAX_SEQ_LENGTH:
            raise ValueError(f"max_seq_length must be between {MIN_MAX_SEQ_LENGTH} and {MAX_MAX_SEQ_LENGTH}")
        self.model_id = model_id
        self.files = files
        self.max_seq_length = int(max_seq_length)
        self.pooling = pooling_for(model_id)
        self._tokenizer = Tokenizer.from_file(files.tokenizer)
        self._session = _load_session(files.model)
        self._input_names = [entry.name for entry in self._session.get_inputs()]
        outputs = [entry.name for entry in self._session.get_outputs()]
        preferred = ("sentence_embedding", "last_hidden_state", "token_embeddings", "pooler_output")
        self._output_name = next((name for name in preferred if name in outputs), outputs[0])
        self.dimensions = int(self._run(["dimension check"], 16).shape[1])
        self._revision = revision  # computed on first use when not given

    @property
    def revision(self) -> str:
        """Identifies the model files, as the plugin's getModelRevision does (md5 of model and tokenizer)."""
        if self._revision is None:
            self._revision = files_revision(self.files)
        return self._revision

    @property
    def fingerprint(self) -> str:
        return build_model_fingerprint(self.engine, self.model_id, self.dimensions)

    @property
    def profile_id(self) -> str:
        return embedding_profile_id(self.model_id, self.max_seq_length, self.revision)

    def _run(self, texts: list[str], max_seq_length: int | None = None) -> np.ndarray:
        input_ids, attention = self._tokenizer.encode_batch(texts, max_seq_length or self.max_seq_length)
        feeds = {}
        for name in self._input_names:
            if name == "input_ids":
                feeds[name] = input_ids
            elif name == "attention_mask":
                feeds[name] = attention
            elif name == "token_type_ids":
                feeds[name] = np.zeros_like(input_ids)
        output = np.asarray(self._session.run([self._output_name], feeds)[0], dtype=np.float32)
        if output.ndim == 2:
            return _l2_normalize(output)
        if output.ndim != 3:
            raise RuntimeError(f"Unsupported ONNX output shape {list(output.shape)}")
        if self.pooling == "cls":
            return _l2_normalize(output[:, 0, :])
        mask = attention[:, :output.shape[1], None].astype(np.float32)
        counts = mask.sum(axis=1)
        pooled = (output * mask).sum(axis=1)
        pooled = np.where(counts > 0, pooled / np.maximum(counts, 1.0), pooled)
        return _l2_normalize(pooled)

    def embed_query(self, text: str) -> np.ndarray:
        return self._run([format_text_for_model(text, "query", self.model_id)])[0]

    def embed_metadata(self, texts: Iterable[str]) -> list[np.ndarray]:
        # One text per run, as the plugin does: padding in a shared batch shifts quantized results slightly.
        return [self._run([format_text_for_model(text, "passage", self.model_id)])[0] for text in texts]

    def embed_passages(self, texts: list[str], batch_size: int = PASSAGE_BATCH_SIZE) -> list[np.ndarray]:
        vectors: list[np.ndarray] = []
        for start in range(0, len(texts), max(1, batch_size)):
            batch = [format_text_for_model(text, "passage", self.model_id) for text in texts[start:start + batch_size]]
            vectors.extend(self._run(batch))
        return vectors


def _load_session(path: Path):
    try:
        import onnxruntime as ort
    except ModuleNotFoundError as error:
        raise ModelNotAvailable(
            "The onnxruntime package is missing: python -m pip install -r requirements.txt") from error
    options = ort.SessionOptions()
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    options.log_severity_level = 3
    return ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


def check_model_files(model: Path, tokenizer: Path) -> None:
    """Raise ModelNotAvailable if a model file or tokenizer cannot be loaded."""
    try:
        Tokenizer.from_file(tokenizer)
        _load_session(model)
    except ModelNotAvailable:
        raise
    except Exception as error:  # noqa: BLE001 - any load failure means the files are unusable
        raise ModelNotAvailable(f"The model files could not be loaded: {error}") from error
