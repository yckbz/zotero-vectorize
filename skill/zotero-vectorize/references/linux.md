# Linux notes

## Zotero data directory

Usually `~/Zotero`, containing `zotero.sqlite` and `storage/`. A custom location set in Zotero is read from its profile (`~/.zotero/zotero/*/prefs.js`). To confirm: Zotero, Edit, Settings, Advanced, Files and Folders, Show Data Directory.

## Setup

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

The model cache is `~/.cache/zotero-vectorize/models` (or `$XDG_CACHE_HOME/zotero-vectorize/models`).

## Pitfalls

- Several Python interpreters: run the scripts with the one that has the requirements installed.
- Zotero installed as a Flatpak keeps its profile under `~/.var/app/org.zotero.Zotero/`; pass `--data-dir` if the data directory is not `~/Zotero`.
