# Troubleshooting

Start with `python scripts/detect_zotero_paths.py --output-dir <store-dir>`: it reports the paths in use, the store format, whether the model is installed and which packages are missing.

## Zotero database

**`zotero.sqlite` not found.** The data directory is not the default. In Zotero open Settings, Advanced, Files and Folders, Show Data Directory, and pass that folder with `--data-dir` (or set `ZOTERO_DATA_DIR`).

**Snapshot fails** (`database is locked`, `could not snapshot`). The scripts copy the database and its write-ahead log and read the copy, so Zotero can normally stay open. If Zotero is writing heavily (a sync or import in progress), wait and retry; if it keeps failing, close Zotero and retry. The scripts never modify `zotero.sqlite`.

**"not a Zotero database".** `--db` points at another SQLite file, such as the plugin's own `zotero-vectorize.sqlite`.

## Packages

**`onnxruntime` or PyMuPDF is missing.** Install `requirements.txt` into the Python that runs the scripts: `python -m pip install -r requirements.txt`. If pip finds no onnxruntime build for the Python version, use a Python version that onnxruntime supports (3.10 or later). PyTorch and sentence-transformers are not used.

## Model

**"The embedding model ... is not installed".** Build and update scripts only report this with `--offline` (or `ZOTERO_VECTORIZE_OFFLINE`, `HF_HUB_OFFLINE`); otherwise they download the model. Install it with `python scripts/download_model.py`, or pass `--model-dir` with a folder holding `tokenizer.json` and an ONNX model. The plugin's copy under `<data-dir>/zotero-vectorize/models/` is used automatically.

**"... has no usable model files".** The folder given with `--model-dir` or `ZOTERO_VECTORIZE_MODEL_DIR` lacks `tokenizer.json` or an ONNX model. Nothing is downloaded into such a folder: point it at the folder that holds the files (often the files sit in a subfolder), or fill it with `python scripts/download_model.py --model-dir <folder>`.

**Download is slow, stalls or fails.** Each file is tried on huggingface.co and then hf-mirror.com, and a transfer that stalls for 30 seconds fails over. Use `--mirror hf-mirror` to try the mirror first, or set `HF_ENDPOINT` to another mirror. Without network access, download the model elsewhere (or copy the plugin's model folder) and pass `--model-dir`.

**Search warns that semantic search is off.** The store's model is not installed here (search never downloads), or the store was made with a remote engine (Ollama, OpenAI-compatible API) the skill cannot run. Results then rank by query words only. Install the model as above to get hybrid results.

**Search warns that the model files differ.** The installed model is another revision than the one that built the store. Results still work; rebuild to make them exact.

## Store

**Blocker "written by zotero-vectorize skill 1.x".** Version 1 stored passages without pages and truncated each one to the model's first 128 tokens, so its vectors cannot be reused. Rebuild with `build_metadata_vectors.py` and `build_fulltext_vectors.py`; the old files are kept as `.bak.1`.

**Blocker "the store holds vectors from ...".** The store was built with another model or engine, or `--model`/`--max-seq-length` asks for different ones. Run without those flags to keep the store's settings, or rebuild with the new ones (both build scripts).

**Blocker "record no embedding profile".** The store came from the plugin's export of a "Legacy or imported" index, whose model files and token limit are unknown. The plugin keeps such vectors apart from its active index, and the skill does too: it can search them (with a warning) but will not add new vectors to them. Rebuild with both build scripts, or export the plugin's active index instead.

**Blocker "different model files".** The model folder now has other files than the ones that built the store, for example a re-download of another revision. Rebuild, or point `--model-dir` at the original files.

**Passages or results differ from the plugin's.** Compare `plan.settings` in the check report with the plugin's settings (`detect_zotero_paths.py` shows them under `plugin_settings`). A store keeps the settings it was built with, and `plan.notes` gives the flags that would follow the plugin. Some differences remain even with identical settings, because PyMuPDF and the plugin's PDF reader do not extract text identically (spacing, ligatures, hyphenation).

**`verify_vector_store.py` reports count mismatches.** A run stopped while writing. Run `apply_incremental_updates.py`: it compares the store with Zotero and repairs what is missing. The previous files are in `.bak.1` and `.bak.2`.

**"damaged at line N".** A store file was truncated or edited. Restore it from `.bak.1` (copy it over the damaged file) or rebuild that part.

## PDFs

**`missing_files` in the check.** The attachment's file is not on this computer, for example because Zotero only syncs files on demand, or a linked file moved. Its passages are removed, as in the plugin; they come back on the next update after the file is downloaded (open it in Zotero once). Linked files saved relative to a base directory need Zotero's "Linked Attachment Base Directory" setting or `--linked-attachment-base`.

**`failures` in the result.** A PDF could not be read (damaged, password-protected). Its earlier passages, if any, are kept, and the next update tries again.

**A PDF has no passages (`no_text`).** It has no text layer, for example a scan without OCR. The skill does not run OCR. Run OCR on the PDF (for example in a PDF editor) and update.

**Page text differs slightly from Zotero's.** The skill reads PDFs with PyMuPDF; Zotero uses pdf.js. Spacing or reading order can differ in complex layouts, but every passage keeps its real page.

## Long runs

**A build or update was interrupted** (Ctrl-C, closed terminal, crash). Work is saved every five minutes, on Ctrl-C and on errors. Run `apply_incremental_updates.py` to continue; it redoes only what is missing. Running a build script again starts the rebuild over.

**Full text is slow.** Embedding takes most of the time, about 0.05 to 0.1 s per passage on a laptop CPU. Only new or changed PDFs are processed by updates. `--max-pdf-pages` (default 64) limits very long documents.

## Rules

- Never run `apply_incremental_updates.py` before reporting the check and getting the user's confirmation.
- Never write into the Zotero data directory, and never edit the store files by hand without `backup_with_retention.py` first.
