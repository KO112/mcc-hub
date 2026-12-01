# MCC Hub

A local FastAPI app for Halo: The Master Chief Collection:
- A clip editor/viewer and encoder for NVIDIA instant-replay clips.
- Halo 3 carnage report stats.

It serves http://localhost:11200 (`/stats`, `/pairings`, `/games`, `/players/<gamertag>`, `/editor`, `/viewer`, `/compare`).

## Layout

- `mcc_hub_app.py`: the app. It holds the clip API and the media routes, and starts the background threads (clip watcher, encoder, carnage report tracker).
- `carnage_report_routes.py`: the carnage report pages and API (Player Stats, Pairings, Games, single games and players).
- `carnage_report_tracker.py`: copies each new report out of MCC's temp folder, with a map/start-time sidecar from its theater film.
- `carnage_report_model.py`: the pydantic-xml models for the reports.
- `carnage_games.py`: loads the archived reports and matches clips to games by saved time.
- `clip_library.py`: the clip watcher, the encode queue, renames and the playback copies.
- `clip_encoder.py`: turns VidCoder presets into ffmpeg runs.
- `clip_compare.py`: test encodes and VMAF for the Compare page.
- `static/`: one HTML page per area (`carnage_reports.html`, `clip_editor.html`, `clip_compare.html`). Plain JS, no build step.
- `data/`: everything the app reads and writes, apart from the clips.
  - `Carnage-Reports/`: the archived reports and their `.json` sidecars. Its `Archive/` subfolder holds reports left out of the stats; they still count as seen.
  - `clip_cache/`: thumbnails and `state.json`.
  - `logs/`: `mcc_hub.log`, which rotates.
  - `clip_map_guesses.json`: maps guessed by eye for clips no report names.
  - `encode_sizes.jsonl`: every target-size encode attempt.
- `scripts/`: one-offs that aren't part of the app (`Carnage-Report.ipynb`). They import the app's modules from one folder up.

Outside this folder:
- **Clips:** `~/Videos/NVIDIA/Halo  The Master Chief Collection` (note the two spaces). It has these subfolders:
  - `Edited/`: manual edits.
  - `Auto/`: automatic encodes.
  - `Compare/`: Compare page test encodes.
  - `Mixed/`: playback copies of clips with the mic on its own track. The browser only plays a file's first audio track.
  - `Compressed/`
- **MCC's reports:** `~/AppData/LocalLow/MCC/Temporary`.
- **VidCoder presets:** rows in `%APPDATA%/VidCoder/VidCoder.sqlite`, not files. Close VidCoder and back the DB up before editing it.

`data/Carnage-Reports`, `data/clip_cache`, `data/logs` and `data/encode_sizes.jsonl` (which every encode appends to) aren't in Git. The reports are backed up to Google Drive.

## Running

It uses the shared venv one level up (`../.venv`, not `MCC/.venv`). It starts at login through `%APPDATA%/Microsoft/Windows/Start Menu/Programs/Startup/mcc-hub.lnk`, which runs `pythonw.exe mcc_hub_app.py`.

- HTML is served with no-cache, so page edits are live after a reload.
- Python changes need a restart:
  1. Make sure no encode is running or queued:
     ```powershell
     Invoke-RestMethod http://localhost:11200/api/jobs | Where-Object { $_.status -in 'running','queued' }
     ```
  2. Stop the app. Filter by name so the shell running this isn't matched too:
     ```powershell
     Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" | Where-Object { $_.CommandLine -match 'mcc_hub_app' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
     ```
  3. Start it detached:
     ```powershell
     explorer.exe "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\mcc-hub.lnk"
     ```
  4. Poll the API until it answers.

## Conventions

- UI labels use Title Case. Sentences and tooltips use sentence case.
- Any script or test that runs ffmpeg or VMAF calls `clip_encoder.limit_cpu()` first. It uses 14 of 16 cores at below normal priority.
- Check layout changes at window widths of 1280, 1707 and 2560 px.
