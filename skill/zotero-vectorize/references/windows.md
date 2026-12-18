# Windows notes

## Zotero data directory

Usually `C:\Users\<UserName>\Zotero`, containing `zotero.sqlite` and `storage\`. A custom location set in Zotero is read from its profile (`%APPDATA%\Zotero\Zotero\Profiles\*\prefs.js`). To confirm: Zotero, Edit, Settings, Advanced, Files and Folders, Show Data Directory.

## Setup (PowerShell)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

The model cache is `%LOCALAPPDATA%\zotero-vectorize\models`.

## Pitfalls

- If `Activate.ps1` is blocked, run `Set-ExecutionPolicy -Scope Process RemoteSigned` in that window, or call `.\.venv\Scripts\python.exe` directly.
- Quote paths with spaces: `--data-dir "D:\My Zotero"`.
- The scripts always write UTF-8. If titles look garbled in a console window, switch it to UTF-8 with `chcp 65001`.
