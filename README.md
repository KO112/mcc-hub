# MCC Hub

A local web app for Halo: The Master Chief Collection on Windows:

- **Clips:** browse, trim, rename and encode NVIDIA instant-replay clips, with an optional slow-motion replay at the end.
  New clips are encoded automatically in the background.
- **Carnage reports:** Halo 3 multiplayer stats from MCC's post-game carnage reports: per-player averages, pairings,
  every game, and single game and player pages. Clips are matched to the game they were saved in.

It runs on your machine at http://localhost:11200 and nothing leaves it.


## Requirements

- **Windows 10 or 11.**
- **Python 3.12 or newer** (tested on 3.13), from [python.org](https://www.python.org/downloads/windows/) or `winget install Python.Python.3.13`.
- **ffmpeg and ffprobe**, on `PATH` or installed with `winget install Gyan.FFmpeg`. The app won't start without them.
  The Compare page also needs an ffmpeg build with `libvmaf`; the winget (gyan.dev "full") build has it.
- **[VidCoder](https://vidcoder.net/)**, for the encoding presets (see [Encoding presets](#encoding-presets)).
  The stats pages work without it, but encoding doesn't.
- **An NVIDIA GPU** that can encode what your presets ask for with NVENC (AV1 needs an RTX 40 series or newer).
- **The NVIDIA App's instant replay**, saving clips to the default
  `%USERPROFILE%\Videos\NVIDIA\Halo  The Master Chief Collection` (note the two spaces).
- **MCC**, which writes each game's carnage report to `%USERPROFILE%\AppData\LocalLow\MCC\Temporary`.
- **Google Chrome** (optional), for the editor's Open in Chrome button.


## Installation

Clone the repo, then run the setup script from its folder:

```powershell
git clone https://github.com/KO112/mcc-hub.git
cd mcc-hub
powershell -ExecutionPolicy Bypass -File .\setup.ps1
```

The script:

1. Finds Python 3.12+ and creates a virtual environment in `.venv\`.
2. Installs the packages in `requirements.txt`.
3. Checks for ffmpeg, and offers to install it with winget if it's missing.
4. Warns if VidCoder's presets or the clip and report folders aren't there yet.
5. Adds a shortcut to your Startup folder so the app starts (without a window) when you log in.
6. Starts the app and opens it in your browser.

Its options:

| Option | What it does |
|---|---|
| `-VenvDir <path>` | Put the virtual environment somewhere else (default: `.venv` in the repo). |
| `-NoStartup` | Don't add the login shortcut. |
| `-ShortcutPath <path>` | Put the login shortcut somewhere else (default: `mcc-hub.lnk` in your Startup folder). |
| `-Force` | Replace an existing login shortcut (otherwise it's left alone). |
| `-NoStart` | Don't start the app at the end. |

Running it again is safe: it reuses the environment and updates the packages.

### Manual setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m mcc_hub
```

`pandas` in `requirements.txt` is only for the notebook in `notebooks/`; the app doesn't need it.


## Usage

Start the app from the repo folder with `.\.venv\Scripts\pythonw.exe -m mcc_hub` (no window) or
`.\.venv\Scripts\python.exe -m mcc_hub` (logs in the console), or log in again if you added the Startup shortcut.
Then open http://localhost:11200.

| Page | What's there |
|---|---|
| `/stats` | Each player's averages, over all games or the last N games, sessions, days or weeks. |
| `/pairings` | The same stats for each pair of players who played together. |
| `/games` | Every archived game, newest first. |
| `/games/<id>`, `/players/<gamertag>` | One game's carnage report, or one player's games. |
| `/editor` | The clip library: trim, rename, encode, and pick a slow-mo range. |
| `/viewer` | The same clips, played whole and as big as possible. |
| `/compare` | Test encodes of one clip with different settings, scored with VMAF. Alt+H hides its tab. |

The filters on the stats pages (game types, minimum length and minimum players) are remembered in your browser.

### Stopping and restarting

The app has no window when started with `pythonw`. To stop it:

```powershell
Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe'" | Where-Object { $_.CommandLine -match 'mcc_hub' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

Check that no encode is running first (http://localhost:11200/api/jobs). To start it again, run the Startup shortcut:

```powershell
explorer.exe "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\mcc-hub.lnk"
```

Restart after pulling Python changes. Changes to `static/` only need a browser reload.


## Encoding presets

Encodes use presets made in VidCoder, read live from `%APPDATA%\VidCoder\VidCoder.sqlite`, so a change in VidCoder
applies to the next encode. ffmpeg does the encoding, and only the settings the MCC presets use are supported. The app
picks a preset by the clip's shape:

| Preset | Used for |
|---|---|
| `MCC` (required) | Everything else, normally 5120x1440 (32:9) clips: crops the middle 16:9. |
| `MCC - No Crop` | 16:9 clips, e.g. 2560x1440. |
| `MCC - Unsquish` | Clips narrower than they are tall: a 32:9 view squished horizontally. |
| `MCC - Unsquish (16:9)` | 1920x1080 clips: a 32:9 view squished to half width. |
| `MCC - Normalize` | 1902x990 clips. |

Any preset missing apart from `MCC` falls back to `MCC`. Other presets you make show up in the editor too. Close
VidCoder before editing its database by hand, and back it up first.


## Where things go

| Path | What's there |
|---|---|
| `data\carnage-reports\` | Every carnage report, copied out of MCC's temp folder, each with a `.json` of its map and start time from the theater film. Move a report into `archive\` to leave it out of the stats. |
| `data\logs\mcc_hub.log` | The app's log, rotated. |
| `data\clip_map_guesses.json` | Maps guessed by eye for clips no report names. |
| `...\Halo  The Master Chief Collection\Edited\` | Encodes made in the editor. |
| `...\Halo  The Master Chief Collection\Auto\` | Automatic encodes. |
| `...\Halo  The Master Chief Collection\Cache\` | Thumbnails and playback copies (remade if deleted), and `state.json`: automatic encodes that failed or that you deleted, so they aren't redone. |

`data\` isn't in Git, so back it up yourself: once MCC clears its temp folder, the archived reports are the only copies.

The port, folders and other settings are constants at the top of the modules in `mcc_hub\` (`PORT` in `app.py`,
`CLIPS_DIR` in `clip_library.py`, `WATCH_DIR` in `carnage_report_tracker.py`, `ENCODER_SLOTS` for the GPUs).
