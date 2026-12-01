# MCC Hub

A local FastAPI app for Halo: The Master Chief Collection:
- A clip editor/viewer and encoder for NVIDIA instant-replay clips.
- Halo 3 carnage report stats.

It serves http://localhost:11200 (`/stats`, `/pairings`, `/games`, `/players/<gamertag>`, `/editor`, `/viewer`, `/compare`).



## Layout

- `mcc_hub/`: the app's Python package (relative imports; run as `python -m mcc_hub`).
  - `__init__.py`: the package docstring.
  - `paths.py`: the shared paths (`ROOT_DIR`, `STATIC_DIR`, `DATA_DIR`).
  - `__main__.py`: starts the app.
  - `app.py`: the clip API and the media routes. It starts the background threads (clip watcher, encoder, carnage report tracker).
  - `carnage_report_routes.py`: the carnage report pages and API (Player Stats, Pairings, Games, single games and players).
  - `carnage_report_tracker.py`: copies each new report out of MCC's temp folder, with a map/start-time sidecar from its theater film.
  - `carnage_report_model.py`: the pydantic-xml models for the reports.
  - `carnage_games.py`: loads the archived reports and matches clips to games by saved time.
  - `clip_library.py`: the clip watcher, the encode queue, renames and the playback copies.
  - `clip_encoder.py`: turns VidCoder presets into ffmpeg runs.
  - `clip_compare.py`: test encodes and VMAF for the Compare page.
- `static/`: one HTML page per area (`carnage_reports.html`, `clip_editor.html`, `clip_compare.html`). Plain JS (classic scripts sharing globals, not modules), no build step. Served at `/static/` with no-cache, like the pages.
  - `css/` and `js/`: each page's own `<page>.css` and `<page>.js`, loaded after `common.css` and `common.js`:
    - `common.css`: the theme colors, the base text, and the header with its tabs.
    - `common.js`: the small helpers (`$`, `esc`, `enc`, `clamp`), `store` (`localStorage` that can't throw), `api()`, `mapLabel`, `jobsSummary`, and Alt+H (hides the Compare tab on every page).
- `data/`: everything the app reads and writes, apart from the clips and their cache.
  - `carnage-reports/`: the archived reports and their `.json` sidecars. Its `archive/` subfolder holds reports left out of the stats; they still count as seen.
  - `logs/`: `mcc_hub.log`, which rotates.
  - `clip_map_guesses.json`: maps guessed by eye for clips no report names.
  - `encode_sizes.jsonl`: every target-size encode attempt.
- `notebooks/`: analysis notebooks that aren't part of the app (`Carnage-Report.ipynb`). They put the folder above on `sys.path` and import from `mcc_hub`.

Outside this folder:
- **Clips:** `~/Videos/NVIDIA/Halo  The Master Chief Collection` (note the two spaces). It has these subfolders:
  - `Edited/`: manual edits.
  - `Auto/`: automatic encodes.
  - `Compare/`: Compare page test encodes.
  - `Cache/`: what the app keeps about the clips.
    - `Thumbs/`: thumbnails.
    - `Mixed/`: playback copies of clips with the mic on its own track. The browser only plays a file's first audio track.
    - `state.json`: automatic encodes the watcher mustn't redo (failed or recycled).
- **MCC's reports:** `~/AppData/LocalLow/MCC/Temporary`.
- **VidCoder presets:** rows in `%APPDATA%/VidCoder/VidCoder.sqlite`, not files. Close VidCoder and back the DB up before editing it.

`data/` isn't in Git (it's backed up to Google Drive).



## Running

It uses the shared venv one level up (`../.venv`, not `MCC/.venv`). It starts at login through `%APPDATA%/Microsoft/Windows/Start Menu/Programs/Startup/mcc-hub.lnk`, which runs `pythonw.exe -m mcc_hub` in this folder.

- HTML is served with no-cache, so page edits are live after a reload.
- Python changes need a restart:
  1. Make sure no encode is running or queued:
     ```powershell
     Invoke-RestMethod http://localhost:11200/api/jobs | Where-Object { $_.status -in 'running','queued' }
     ```
  2. Stop the app. Filter by name so the shell running this isn't matched too:
     ```powershell
     Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" | Where-Object { $_.CommandLine -match 'mcc_hub' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
     ```
  3. Start it detached:
     ```powershell
     explorer.exe "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\mcc-hub.lnk"
     ```
  4. Poll the API until it answers.



## Conventions

- UI labels use Title Case. Sentences and tooltips use sentence case.
- Text files use LF line endings only (`.gitattributes` enforces it in Git).
- Python imports name modules, never what's in them: `import typing` then `typing.Literal`, `from . import paths` then `paths.DATA_DIR`. `from __future__ import annotations` is the only `from x import Name`.
- Any script or test that runs ffmpeg or VMAF calls `clip_encoder.limit_cpu()` first. It uses 14 of 16 cores at below normal priority.
- Check layout changes at window widths of 1280, 1707 and 2560 px.
