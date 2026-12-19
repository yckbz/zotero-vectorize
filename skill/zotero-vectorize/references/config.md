# Configuration

## Paths

Each path is taken from the first source that sets it: the flag, the environment variable, Zotero's own settings (from the most recently used Zotero profile), then the default.

| Path | Flag | Environment variable | Default |
|---|---|---|---|
| Zotero data directory | `--data-dir` | `ZOTERO_DATA_DIR` | Zotero's custom data directory setting, else `~/Zotero` |
| Zotero database | `--db` | `ZOTERO_DB` | `<data-dir>/zotero.sqlite` |
| Attachment storage | `--storage-dir` | `ZOTERO_STORAGE` | `<data-dir>/storage` |
| Base directory of linked files with relative paths | `--linked-attachment-base` | `ZOTERO_LINKED_ATTACHMENT_BASE` | Zotero's "Linked Attachment Base Directory" setting |
| Vector store | `--output-dir` | `ZOTERO_VECTORS_DIR` | `./zotero-vectors` (relative to the current folder) |

`--snapshot-db <file>` reads an existing snapshot instead of taking a new one.

## Embedding model

| What | Flag | Environment variable | Default |
|---|---|---|---|
| Model id | `--model` | | the store's model, else the plugin's local model, else `Xenova/paraphrase-multilingual-MiniLM-L12-v2` |
| Model folder (used alone, never downloaded into) | `--model-dir` | `ZOTERO_VECTORIZE_MODEL_DIR` | |
| Skill's model cache | | `ZOTERO_VECTORIZE_MODEL_CACHE` | `~/.cache/zotero-vectorize/models` (`$XDG_CACHE_HOME` if set); Windows `%LOCALAPPDATA%\zotero-vectorize\models` |
| Never download | `--offline` | `ZOTERO_VECTORIZE_OFFLINE=1` or `HF_HUB_OFFLINE=1` | downloads allowed in build and update scripts |
| Download host tried first | `--mirror huggingface` or `hf-mirror` | `HF_ENDPOINT` (tried before both) | the plugin's choice, else `huggingface`; the other host is the fallback |

Without `--model-dir`, the model is looked for in this order:

1. the plugin's copy, read only: the model folder set in the plugin (when the model is the plugin's), then `<data-dir>/zotero-vectorize/models/<model id with / replaced by -->`;
2. the skill's cache;
3. a download into the skill's cache (build and update scripts only; search falls back to keyword matching).

A model folder needs `tokenizer.json` and one of `model_quantized.onnx`, `onnx/model_quantized.onnx`, `model.onnx` or `onnx/model.onnx`. The files are downloaded with a 30-second stall timeout, kept under temporary names until the model loads, and then moved into place.

The plugin's models (`download_model.py --list`):

| Model | Dimensions | Size | Notes |
|---|---|---|---|
| `Xenova/paraphrase-multilingual-MiniLM-L12-v2` | 384 | ~113 MB | default; Chinese and English, cross-lingual |
| `onnx-community/gte-multilingual-base` | 768 | ~325 MB | stronger, longer passages |
| `Xenova/paraphrase-multilingual-mpnet-base-v2` | 768 | ~266 MB | sentence and abstract semantics |
| `Xenova/multilingual-e5-small` | 384 | ~113 MB | may favor same-language results |
| `Xenova/bge-small-zh-v1.5` | 512 | ~25 MB | Chinese |
| `Xenova/all-MiniLM-L6-v2` | 384 | ~23 MB | English only, fast |

## The plugin's settings

When the Zotero Vectorize plugin is installed, the skill reads the plugin's settings from Zotero's `prefs.js` (in the most recently used Zotero profile) and follows them, so its index and its search match the plugin's. It reads only these settings, never API keys:

- index settings (model, token limit, passage size and overlap, pages per PDF), for a new store or one the plugin exported;
- the model folder set in the plugin, and the download mirror;
- search settings (semantic weight, notation matching, skipping reference lists).

A store the skill built keeps the settings it was built with. When the plugin's differ, the check and update reports say so in `plan.notes`, with the flags that would follow the plugin. `detect_zotero_paths.py` shows what it found under `plugin_settings`.

- Flags always come first.
- `ZOTERO_VECTORIZE_IGNORE_PLUGIN_SETTINGS=1` makes the skill ignore the plugin's settings and use the plugin's defaults instead.
- When the plugin embeds with Ollama or an API model, which the skill cannot run, the skill uses the local default model. The plugin then imports the skill's vectors as a separate index.

## Index settings

The defaults and ranges are the plugin's. Each setting comes from the first of these that sets it: the flag, the store's own settings, the plugin's settings, the default. Flags are only needed to build with other settings.

| Setting | Flag | Default | Range | Plugin setting |
|---|---|---|---|---|
| Tokens per text | `--max-seq-length` | 512 | 64-512 | hidden preference `localMaxSeqLength` |
| Characters per passage | `--chunk-size` | 1024 | 180-2000 | Chunk Size (chars) |
| Characters shared by neighbouring passages | `--chunk-overlap` | 128 | 0-600 | Chunk Overlap (chars) |
| Pages read per PDF | `--max-pdf-pages` | 64 | 0-1000 (0: all) | Max PDF Pages per File |

- A different model or token limit cannot be mixed into an existing store: updates stop with a blocker, and a build starts the store over (the previous files remain as backups).
- A different passage layout on an update re-reads every PDF with the new layout.
- Batch sizes are fixed (metadata one item at a time, passages eight at a time) because the quantized model's output depends slightly on batch composition; this keeps vectors identical in kind to the plugin's. The 1.x flags `--batch-size`, `--metadata-batch-size` and `--fulltext-batch-size` are accepted and ignored.

## Search settings

`search_papers.py` ranks as the plugin's `search_papers` tool does: hybrid ranking, eight papers, two passages per paper, with the plugin's search settings. Where the plugin's setting is unchanged, the default applies (semantic weight 0.35 for local models, the two switches off). Flags override them:

| Flag | Plugin setting |
|---|---|
| `--semantic-weight 0..1` | Semantic Weight (0 = lexical, 1 = dense vector) |
| `--normalize-notation`, `--no-normalize-notation` | Match plain digits to superscript and subscript digits |
| `--skip-reference-passages`, `--no-skip-reference-passages` | Skip reference lists in full-text search |

`find_related_papers.py` also follows the plugin's notation setting, or `--normalize-notation` / `--no-normalize-notation`.

## Output layout

```text
<store-dir>/
  metadata_vectors.json         one entry per Zotero item
  fulltext_vectors.json         one entry per PDF passage
  vector_store_metadata.json    model, counts and the skill's update state
  README.md                     summary of the store, rewritten on every update
  *.json.bak.1, *.json.bak.2    the two previous versions of each file
  snapshots/                    the last two database snapshots taken by builds and updates (checks use a temporary copy)
  .zotero-vectorize.lock        locked while a build or update runs, so two cannot run at once
```

The JSON files and `README.md` contain no paths of the machine that wrote them, so the store can be moved or shared. Leave `snapshots/` out when sharing: it holds copies of the whole Zotero database.

## Dependencies

Python 3.10 or later, and `requirements.txt`: `numpy`, `regex`, `onnxruntime` (the model), `pymupdf` (PDF text). No PyTorch is needed. Install into a virtual environment when possible.
