"""MCC Hub's app: the clip API & media routes, plus the carnage report pages & API from `carnage_report_routes.py`.

Also runs the clip watcher, the encoder & the carnage report tracker in the background. Started by `__main__.py`.
"""

# Delay annotations evaluation to allow forward references
from __future__ import annotations

# Standard
import contextlib
import datetime
import logging
import logging.handlers
import pathlib
import subprocess
import sys
import typing
import winreg

# External
import fastapi
import fastapi.responses
import fastapi.staticfiles
import pydantic
import uvicorn

# Internal
from . import carnage_games
from . import carnage_report_routes
from . import carnage_report_tracker as tracker
from . import clip_compare
from . import clip_encoder as encoder
from . import clip_library as clips
from . import paths

logger = logging.getLogger("mcc_hub")

HOST = "localhost"
PORT = 11200
LOG_DIR = paths.DATA_DIR / "logs"
INDEX_HTML = paths.STATIC_DIR / "clip_editor.html"
COMPARE_HTML = paths.STATIC_DIR / "clip_compare.html"

# Maps guessed from the video for clips no carnage report names one for, keyed by when the clip was saved
#   (its file's modified time, which renames keep): {"2026-09-29T22:09:48": {"clip": "In-the-Crack-01", "map": "Guardian"}}
MAP_GUESSES_JSON = paths.DATA_DIR / "clip_map_guesses.json"


class MapGuess(pydantic.BaseModel):
    """A map guessed by eye for a clip no carnage report names (a value in MAP_GUESSES_JSON)."""
    clip: str = ""  # The clip's name when the guess was made (just for reading the file)
    map: str


MAP_GUESSES = pydantic.TypeAdapter(dict[str, MapGuess])  # MAP_GUESSES_JSON's contents

library = clips.ClipLibrary()
comparer = clip_compare.Comparer()


####################################################################################################
# API models


class PresetInfo(pydantic.BaseModel):
    """A VidCoder preset, as the editor needs it: its name, label & the frame it outputs."""
    name: str
    quality_label: str
    video_encoder: str
    sizing_mode: str
    width: int
    height: int
    crop: dict[str, int]  # Source pixels to remove from each side


class OutputFile(pydantic.BaseModel):
    """An encode of a clip, automatic or a manual edit."""
    file_name: str
    kind: typing.Literal["auto", "edit"]
    size_mb: float
    modified: datetime.datetime
    range: tuple[float, float] | None      # An edit's start & end in the original, in seconds
    slowmo: encoder.SlowMo | None          # The range an edit replays in slow motion at its end, if any
    info: encoder.VideoInfo | None = None  # Only for the opened clip (ClipDetail)


class ClipGame(pydantic.BaseModel):
    """The Halo 3 game a clip was recorded in, from its carnage report."""
    game_id: str
    game_type: str
    map_name: str | None
    map_variant: str | None
    started_at: datetime.datetime
    ended_at: datetime.datetime
    duration_seconds: int
    offset_seconds: float  # When the clip was saved, from the start of the game (past the end if saved after the game)
    url: str               # The game's carnage report page


class ClipSummary(pydantic.BaseModel):
    """An original clip in the clip list, with its encodes, any job on it, and the game it was saved in."""
    stem: str
    file_name: str
    modified: datetime.datetime
    size_mb: float
    unnamed: bool
    outputs: list[OutputFile]
    job: clips.Job | None
    failed_auto: str | None
    game: ClipGame | None
    map_guess: str | None = None  # Guessed from the video, when no carnage report names the map


class ClipDetail(ClipSummary):
    """The opened clip: its summary plus what ffprobe says about it, and the preset that fits its shape."""
    duration: float
    width: int
    height: int
    fps: float
    video_codec: str
    suggested_preset: str


class GenerateRequest(pydantic.BaseModel):
    """An edit to encode: the preset, the range to keep, an optional slow-mo replay, and a name for it."""
    preset: str
    start: float = pydantic.Field(ge=0)
    end: float = pydantic.Field(gt=0)
    slowmo: encoder.SlowMo | None = None
    name: str | None = None


class RenameRequest(pydantic.BaseModel):
    """A new name for a clip (its encodes follow it)."""
    name: str


class CompareVariant(pydantic.BaseModel):
    """A Compare page test encode setting, without its ffmpeg args."""
    key: str
    label: str
    note: str


class CompareClip(pydantic.BaseModel):
    """A clip on the Compare page, with each variant's test encode."""
    stem: str
    file_name: str
    size_mb: float
    width: int
    height: int
    fps: float
    encodes: list[clip_compare.CompareEncode]


####################################################################################################
# Helpers


def preset_info(preset: encoder.Preset) -> PresetInfo:
    """The editor's view of a preset."""
    profile = preset.profile
    return PresetInfo(
        name = preset.name,
        quality_label = preset.quality_label,
        video_encoder = profile.video_encoder,
        sizing_mode = profile.sizing_mode,
        width = profile.width,
        height = profile.height,
        crop = profile.crop.model_dump(by_alias=True),
    )


def output_file(path: pathlib.Path) -> OutputFile:
    """An encode's details, from its file and its name (which holds the edit's range & slow-mo)."""
    stat = path.stat()
    owner = clips.output_owner(path.stem)
    assert owner is not None
    return OutputFile(
        file_name=path.name, kind=owner[1], size_mb=stat.st_size / encoder.MIB,
        modified=datetime.datetime.fromtimestamp(stat.st_mtime), range=clips.edit_range(path.stem),
        slowmo=clips.edit_slowmo(path.stem),
    )


def clip_game(saved_at: datetime.datetime, games: list[carnage_games.LoadedGame]) -> ClipGame | None:
    """The game a clip saved at `saved_at` was recorded in, if any of `games` covers that time."""
    if not (game := carnage_games.game_at(games, saved_at)):
        return None
    return ClipGame(
        game_id = game.game_id,
        game_type = game.report.game_type_name.value,
        map_name = game.meta.map_name,
        map_variant = game.meta.map_variant,
        started_at = game.started_at,
        ended_at = game.ended_at,
        duration_seconds = game.duration_seconds,
        offset_seconds = (saved_at - game.started_at).total_seconds(),
        url = f"/games/{game.game_id}",
    )


def load_map_guesses() -> dict[str, str]:
    """Guessed maps by saved time (see MAP_GUESSES_JSON)."""
    try:
        guesses = MAP_GUESSES.validate_json(MAP_GUESSES_JSON.read_bytes())
    except FileNotFoundError:
        return {}
    except (OSError, pydantic.ValidationError) as error:
        logger.warning("Couldn't read %s: %s", MAP_GUESSES_JSON.name, error)
        return {}
    return {saved_at: guess.map for saved_at, guess in guesses.items()}


def clip_summary(
    path: pathlib.Path, outputs: dict[str, list[pathlib.Path]], active: dict[str, clips.Job], games: list[carnage_games.LoadedGame],
    map_guesses: dict[str, str],
) -> ClipSummary:
    """A clip's entry in the clip list. The other arguments are loaded once per list rather than per clip."""
    stat = path.stat()
    key = path.stem.lower()
    modified = datetime.datetime.fromtimestamp(stat.st_mtime)
    game = clip_game(modified, games)
    return ClipSummary(
        stem = path.stem,
        file_name = path.name,
        modified = modified,
        size_mb = stat.st_size / encoder.MIB,
        unnamed = clips.is_unnamed(path.stem),
        outputs = sorted((output_file(output) for output in outputs.get(key, [])), key=lambda o: o.modified, reverse=True),
        job = active.get(key),
        failed_auto = library.state.failed_auto.get(path.name),
        game = game,
        map_guess = None if game and game.map_name else map_guesses.get(modified.isoformat(timespec="seconds")),
    )


def original_or_404(stem: str) -> pathlib.Path:
    """The original clip named `stem`, or a 404 if there isn't one."""
    try:
        return clips.find_original(stem)
    except FileNotFoundError:
        raise fastapi.HTTPException(status_code=404, detail="Clip not found") from None


def media_file(folder: typing.Literal["clips", "edited"], file_name: str) -> fastapi.responses.FileResponse:
    """An original ("clips") or an encode ("edited", in whichever folder its kind lives)."""
    directory = clips.CLIPS_DIR if folder == "clips" else clips.output_path(file_name).parent
    path = (directory / file_name).resolve()
    if path.parent != directory.resolve() or not path.is_file():
        raise fastapi.HTTPException(status_code=404, detail="File not found")
    return fastapi.responses.FileResponse(path, media_type="video/mp4" if path.suffix.lower() == ".mp4" else None)


####################################################################################################
# App


@contextlib.asynccontextmanager
async def lifespan(app: fastapi.FastAPI):
    """Runs the background threads (clip watcher, encoders, Compare worker, carnage report tracker) while the app is up."""
    encoder.limit_cpu()
    stop_event = clips.start_in_background(library)
    comparer.start(stop_event)
    stop_tracker = tracker.start_in_background()
    yield
    stop_event.set()
    stop_tracker.set()


class NoCacheStaticFiles(fastapi.staticfiles.StaticFiles):
    """The pages' CSS & JS, revalidated on every load (like the pages), so edits show up after a reload."""

    def file_response(self, *args: typing.Any, **kwargs: typing.Any):
        """The file, with a no-cache header."""
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app = fastapi.FastAPI(title="MCC Hub", lifespan=lifespan)
app.include_router(carnage_report_routes.router)
app.mount("/static", NoCacheStaticFiles(directory=paths.STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> fastapi.responses.RedirectResponse:
    """Player Stats (whose page also forwards old "/#<clip>" & "/#/<report>" links, as the hash isn't sent here)."""
    return fastapi.responses.RedirectResponse("/stats")


@app.get("/editor", include_in_schema=False)
@app.get("/viewer", include_in_schema=False)
def clip_editor_page() -> fastapi.responses.FileResponse:
    """The clip editor, in the mode its path names."""
    return fastapi.responses.FileResponse(INDEX_HTML, headers={"Cache-Control": "no-cache"})


@app.get("/compare", include_in_schema=False)
def compare_page() -> fastapi.responses.FileResponse:
    """The Compare page."""
    return fastapi.responses.FileResponse(COMPARE_HTML, headers={"Cache-Control": "no-cache"})


@app.get("/api/presets")
def get_presets() -> list[PresetInfo]:
    """The user-made VidCoder presets."""
    return [preset_info(preset) for preset in encoder.load_presets()]


@app.get("/api/clips")
def get_clips() -> list[ClipSummary]:
    """Every original clip, newest first."""
    outputs = clips.outputs_by_original()
    active = library.active_jobs_by_clip()
    games = carnage_games.load_games()
    map_guesses = load_map_guesses()
    return [clip_summary(path, outputs, active, games, map_guesses) for path in clips.list_originals()]


@app.get("/api/clips/{stem}")
def get_clip(stem: str) -> ClipDetail:
    """One clip in detail, with each encode probed too."""
    path = original_or_404(stem)
    info = clips.probe(path)
    summary = clip_summary(path, clips.outputs_by_original(), library.active_jobs_by_clip(), carnage_games.load_games(),
                           load_map_guesses())
    for output in summary.outputs:
        try:
            output.info = clips.probe(clips.output_path(output.file_name))
        except (OSError, subprocess.CalledProcessError, KeyError, IndexError, ValueError) as error:
            logger.warning("Couldn't probe %s: %s", output.file_name, error)
    return ClipDetail(**dict(summary), **info.model_dump(), suggested_preset=clips.suggest_preset(path, info))


@app.get("/api/clips/{stem}/thumb", include_in_schema=False)
def get_thumbnail(stem: str) -> fastapi.responses.FileResponse:
    """A clip's thumbnail, made when missing or older than the clip."""
    original_or_404(stem)
    return fastapi.responses.FileResponse(clips.thumbnail(stem), headers={"Cache-Control": "max-age=86400"})


@app.post("/api/clips/{stem}/generate")
def generate(stem: str, request: GenerateRequest) -> clips.Job:
    """Queue an edit of the clip (the name is checked now, so a bad one fails here rather than in the queue)."""
    original_or_404(stem)
    try:
        if request.name:
            library.resolve_name(stem, request.name)  # Validate now rather than failing in the queue
        return library.submit_edit(stem, request.preset, request.start, request.end, request.name, request.slowmo)
    except (KeyError, ValueError) as error:
        raise fastapi.HTTPException(status_code=400, detail=str(error).strip("'\"")) from None


@app.post("/api/clips/{stem}/rename")
def rename(stem: str, request: RenameRequest) -> clips.Job:
    """Queue a rename of the clip and its encodes."""
    original_or_404(stem)
    try:
        library.resolve_name(stem, request.name)
        return library.submit_rename(stem, request.name)
    except ValueError as error:
        raise fastapi.HTTPException(status_code=400, detail=str(error)) from None


@app.post("/api/clips/{stem}/auto")
def rerun_auto(stem: str) -> clips.Job:
    """Queue the clip's automatic encode again (e.g. after it failed or was deleted)."""
    original_or_404(stem)
    return library.retry_auto(stem)


@app.delete("/api/clips/{stem}")
def delete_clip(stem: str) -> list[str]:
    """Move the clip and all its encodes to the Recycle Bin."""
    original_or_404(stem)
    try:
        return library.delete(stem)
    except ValueError as error:
        raise fastapi.HTTPException(status_code=409, detail=str(error)) from None
    except OSError as error:
        raise fastapi.HTTPException(status_code=500, detail=str(error)) from None


@app.delete("/api/clips/{stem}/outputs/{file_name}")
def recycle_output(stem: str, file_name: str) -> None:
    """Move one of the clip's encodes to the Recycle Bin."""
    original_or_404(stem)
    try:
        library.recycle_output(stem, file_name)
    except FileNotFoundError as error:
        raise fastapi.HTTPException(status_code=404, detail=str(error)) from None
    except ValueError as error:
        raise fastapi.HTTPException(status_code=409, detail=str(error)) from None
    except OSError as error:
        raise fastapi.HTTPException(status_code=500, detail=str(error)) from None


@app.get("/api/jobs")
def get_jobs() -> list[clips.Job]:
    """Running & queued jobs first, then recently finished ones."""
    jobs = list(library.jobs.values())
    order = {"running": 0, "queued": 1}
    return sorted(jobs, key=lambda job: (order.get(job.status, 2), -(job.finished_at or job.created_at).timestamp()))


@app.delete("/api/jobs/{job_id}")
def cancel_job(job_id: int) -> clips.Job:
    """Cancel a queued or running job."""
    if job_id not in library.jobs:
        raise fastapi.HTTPException(status_code=404, detail="Job not found")
    return library.cancel(job_id)


@app.post("/api/files/{folder}/{file_name}/reveal")
def reveal_file(folder: typing.Literal["clips", "edited"], file_name: str) -> None:
    """Open Explorer with the file selected."""
    path = media_file(folder, file_name).path
    # Explorer parses its own command line: the path must be quoted after "/select,"
    #   (a list argument would quote the whole "/select,<path>" when the path has spaces, which Explorer ignores and just opens Documents)
    subprocess.Popen(f'explorer.exe /select,"{path}"')


def chrome_path() -> str:
    """Google Chrome's chrome.exe (the machine-wide install first: HKCU's App Path is Chromium on this PC)."""
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        with contextlib.suppress(OSError):
            return winreg.QueryValue(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe")
    raise fastapi.HTTPException(status_code=500, detail="Chrome isn't installed")


@app.post("/api/files/{folder}/{file_name}/chrome")
def open_in_chrome(folder: typing.Literal["clips", "edited"], file_name: str) -> None:
    """Open the file's file:/// URL in a new Chrome tab (a page can't link to file:/// itself, Chrome blocks that)."""
    path = media_file(folder, file_name).path
    subprocess.Popen([chrome_path(), path.as_uri()])


@app.post("/api/files/{folder}/{file_name}/copy")
def copy_file(folder: typing.Literal["clips", "edited"], file_name: str) -> None:
    """Put the file on the clipboard, ready to paste into Discord etc."""
    path = media_file(folder, file_name).path
    literal = str(path).replace("'", "''")
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", f"Set-Clipboard -LiteralPath '{literal}'"],
        check=True, creationflags=encoder.NO_WINDOW,
    )


@app.get("/api/compare/variants")
def get_compare_variants() -> list[CompareVariant]:
    """The test encode settings the Compare page offers."""
    return [CompareVariant(key=v.key, label=v.label, note=v.note) for v in clip_compare.VARIANTS.values()]


@app.get("/api/compare")
def get_compared_clips() -> dict[str, list[str]]:
    """Which clips have test encodes (lower-cased stems), & of which variants."""
    return comparer.clips_with_encodes()


@app.get("/api/compare/{stem}")
def get_compare_clip(stem: str) -> CompareClip:
    """A clip's test encodes, and the details the Compare page shows."""
    path = original_or_404(stem)
    info = encoder.probe(path)
    return CompareClip(
        stem=path.stem, file_name=path.name, size_mb=round(path.stat().st_size / encoder.MIB, 2),
        width=info.width, height=info.height, fps=info.fps, encodes=comparer.encodes(path),
    )


@app.post("/api/compare/{stem}/{variant}")
def add_compare_encode(stem: str, variant: str) -> None:
    """Queue a test encode of the clip (it's scored with VMAF once done)."""
    if variant not in clip_compare.VARIANTS:
        raise fastapi.HTTPException(status_code=404, detail="No such variant")
    comparer.add(original_or_404(stem), variant)


@app.delete("/api/compare/{stem}/{variant}")
def recycle_compare_encode(stem: str, variant: str) -> None:
    """Move a test encode to the Recycle Bin, and delete its score."""
    if variant not in clip_compare.VARIANTS:
        raise fastapi.HTTPException(status_code=404, detail="No such variant")
    try:
        comparer.recycle(original_or_404(stem), variant)
    except OSError as error:  # Not there, or in use
        raise fastapi.HTTPException(status_code=409, detail=str(error)) from None


@app.get("/media/compare/{file_name}", include_in_schema=False)
def get_compare_video(file_name: str) -> fastapi.responses.FileResponse:
    """A test encode, to play."""
    if not (path := clip_compare.media_path(file_name)):
        raise fastapi.HTTPException(status_code=404, detail="File not found")
    return fastapi.responses.FileResponse(path, media_type="video/mp4")


@app.get("/media/clips/{file_name}", include_in_schema=False)
def get_original_video(file_name: str) -> fastapi.responses.FileResponse:
    """The original, or for one with the mic on its own track, a copy with it mixed in (the browser only plays the first)."""
    return fastapi.responses.FileResponse(clips.playback_file(media_file("clips", file_name).path), media_type="video/mp4")


@app.get("/media/edited/{file_name}", include_in_schema=False)
def get_edited_video(file_name: str) -> fastapi.responses.FileResponse:
    """An encode, to play."""
    return media_file("edited", file_name)


def configure_logging() -> None:
    """Log to a rotating file in LOG_DIR, plus the console when there is one."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(LOG_DIR / "mcc_hub.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"),
    ]
    if sys.stderr is None:
        # pythonw has no console, so stray prints/tracebacks go to a file instead
        sys.stdout = sys.stderr = open(LOG_DIR / "mcc_hub_stderr.log", "a", encoding="utf-8", buffering=1)
    else:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)


def main() -> None:
    """Start the app (with its background threads) and serve it until stopped."""
    configure_logging()
    logger.info("Starting on http://%s:%d", HOST, PORT)
    uvicorn.run(app, host=HOST, port=PORT, log_config=None, access_log=False)
