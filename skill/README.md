# Zotero Vectorize skill

The [Zotero desktop plugin](../README.md) is the main application in this repository. The skill in [`skill/zotero-vectorize/`](zotero-vectorize/SKILL.md) builds, updates and searches the same index from a command line or an agent, without Zotero running.

It follows the plugin's logic, ported to Python:

- PDF passages are split page by page with the plugin's chunker (1024 characters, 128 overlap), so every passage cites its real page.
- The model, tokenizer and pooling are the plugin's (`Xenova/paraphrase-multilingual-MiniLM-L12-v2` on ONNX Runtime by default), and the store records the same embedding profile, so the plugin imports the vectors into its active index.
- Updates use the plugin's rules: metadata hashes, file MD5s, passage layout, retries of unreadable PDFs, removal of passages whose file is gone. Unchanged passages keep their vectors.
- Search uses the plugin's hybrid ranking and returns what its MCP tools `search_papers`, `find_related_papers` and `get_fulltext` return.
- Where the plugin is installed, new stores and searches follow its settings (read from Zotero's `prefs.js`), so the skill's passages and rankings match the plugin's.

Zotero is only read, through a snapshot of its database. The store files are written atomically, and the two previous versions of each are kept.

## Install

```sh
python3 -m pip install -r skill/zotero-vectorize/requirements.txt
```

The scripts need Python 3.10 or later with `numpy`, `regex`, `onnxruntime` and `pymupdf`. See [the skill instructions](zotero-vectorize/SKILL.md), the [configuration reference](zotero-vectorize/references/config.md) and the [data format](zotero-vectorize/references/data-format.md).

## Test

```sh
python3 -m unittest discover -s skill/tests
```

The tests use a synthetic Zotero library and PDFs, and need no model or network. `tests/fixtures/plugin_parity.json` holds outputs of the plugin's TypeScript (chunker, tokenizer, lexical scoring, search, embedding profile) that the Python ports must reproduce. After changing that TypeScript, regenerate it from the repository root:

```sh
npm ci   # once, for esbuild
node skill/tests/fixtures/generate_plugin_parity.mjs
```

## Validate and package

```sh
python3 -m pip install pyyaml
python3 tools/quick_validate.py skill/zotero-vectorize
python3 tools/package_skill.py skill/zotero-vectorize dist
```

The packager creates `dist/zotero-vectorize.skill` for import into OpenClaw.

## Upgrading from skill 1.x

Version 1 split PDFs into 800-word passages that the model truncated to their first 128 tokens, and recorded page 1 for every passage. Its stores cannot be updated: the scripts report them and ask for a rebuild with `build_metadata_vectors.py` and `build_fulltext_vectors.py`. The script names and the common flags (`--data-dir`, `--db`, `--storage-dir`, `--output-dir`, `--model`, `--snapshot-db`, `--item-id`, `--limit`, `--keep`) are unchanged. `--chunk-size` and `--chunk-overlap` now count characters.
