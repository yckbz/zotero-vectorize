# macOS notes

## Zotero data directory

Usually `/Users/<user>/Zotero`, containing `zotero.sqlite` and `storage/`. A custom location set in Zotero is read from its profile (`~/Library/Application Support/Zotero/Profiles/*/prefs.js`). To confirm: Zotero, Settings, Advanced, Files and Folders, Show Data Directory.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

The model cache is `~/.cache/zotero-vectorize/models`. If the Zotero plugin already downloaded the model, it is read from `~/Zotero/zotero-vectorize/models/` instead.

## Pitfalls

- The system Python may be too old: use Python 3.10 or later (python.org, Homebrew or uv).
- Files kept only in iCloud or another on-demand cloud folder count as missing until they are downloaded.
