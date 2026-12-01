"""Manage the MCC clips folder: find clips & their encodes, rename them, and run encode jobs.

- Originals stay in `CLIPS_DIR`; encodes go in subfolders of it, named after their original:
  - `AUTO_DIR/<clip>-auto.mp4`: the automatic full-length encode with the suggested preset
  - `OUTPUT_DIR/<clip>-<quality>-<start>-<end>[-slow-<start>-<end>-<speed>x[-zoom-<percent>]][-<preset>].mp4`: manual edits
    (VidCoder's `{source}-{quality}-{range}` format), optionally with a slow-mo range replayed at the end (magnified)
- A watcher thread queues an automatic encode for every clip that has no encodes yet (newest first), once
  NVIDIA has finished writing it. It also moves stray encodes (from `CLIPS_DIR`, or auto ones in `OUTPUT_DIR`) where
  they belong.
- Jobs (encodes and renames) run on a pool of workers on the GPU (`ENCODER_SLOTS`), manual ones ahead
  of automatic ones. A clip only ever has one job running at a time, so renames never race an encode reading it.

Normally started as background threads by `app.py`.
"""

# Delay annotations evaluation to allow forward references
from __future__ import annotations

# Standard
import contextlib
import ctypes
import ctypes.wintypes
import datetime
import itertools
import logging
import os
import pathlib
import queue
import re
import threading
import time
import typing

# External
import pydantic

# Internal
from . import clip_encoder as encoder

logger = logging.getLogger("clip_library")

CLIPS_DIR = pathlib.Path.home() / "Videos" / "NVIDIA" / "Halo  The Master Chief Collection"
OUTPUT_DIR = CLIPS_DIR / "Edited"  # Manual edits (its subfolders are ignored, so old encodes can be archived there)
AUTO_DIR = CLIPS_DIR / "Auto"
CACHE_DIR = CLIPS_DIR / "Cache"  # What the app keeps about the clips (beside them, not in the repo)
THUMB_DIR = CACHE_DIR / "Thumbs"
MIXED_DIR = CACHE_DIR / "Mixed"  # Copies of clips with the mic on its own track, mixed in for playback (see playback_file)
STATE_FILE = CACHE_DIR / "state.json"

VIDEO_SUFFIXES = {".mp4", ".mkv", ".mov"}
POLL_INTERVAL = 5.0
STABLE_SECONDS = 10.0  # A new clip must be this old (and not growing) before it's encoded
RENAME_TIMEOUT = 15.0  # Keep retrying a rename this long while e.g. the browser still has the file open
JOB_HISTORY = 200

# One encode worker per entry, each pinned to a CUDA device. Only the RTX 4090 (0) can encode AV1: three at once on its
# two NVENC engines was ~17% faster than two, a fourth only ~6% more (2026-10-31). The RTX 3080 Ti (1) can add a
# worker of its own if the presets ever go back to HEVC
ENCODER_SLOTS = (0, 0, 0)

TIME_PATTERN = r"\d+\.\d\d\.\d\d(?:\.\d+)?"
EDIT_TAIL_RE = re.compile(
    rf"-(?P<quality>[\w.]+?)-(?P<start>{TIME_PATTERN})-(?P<end>{TIME_PATTERN})"
    rf"(?:-slow-(?P<slow_start>{TIME_PATTERN})-(?P<slow_end>{TIME_PATTERN})-(?P<speed>\d+(?:\.\d+)?)x(?:-zoom-(?P<zoom>\d+(?:\.\d+)?))?)?(?:-(?P<preset>[\w+-]+))?$"
)
AUTO_TAIL = "-auto"
UNNAMED_RE = re.compile(r"\d{4}\.\d\d\.\d\d - \d\d\.\d\d\.\d\d\.\d+\.DVR$")  # NVIDIA's default clip names
NUMBERED_RE = re.compile(r"-\d{2,}$")
INVALID_NAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


####################################################################################################
# Naming


def output_owner(stem: str) -> tuple[str, typing.Literal["auto", "edit"]] | None:
    """For an encode's file stem, the stem of the original it came from & what kind of encode it is."""
    if stem.endswith(AUTO_TAIL):
        return stem[: -len(AUTO_TAIL)], "auto"
    if match := EDIT_TAIL_RE.search(stem):
        return stem[: match.start()], "edit"
    return None


def edit_range(stem: str) -> tuple[float, float] | None:
    """The (start, end) seconds an edit was cut from, read back from its file name."""
    if match := EDIT_TAIL_RE.search(stem):
        return parse_time(match["start"]), parse_time(match["end"])
    return None


def edit_slowmo(stem: str) -> encoder.SlowMo | None:
    """The slow-mo range an edit ends with, read back from its file name."""
    if (match := EDIT_TAIL_RE.search(stem)) and match["slow_start"]:
        return encoder.SlowMo(
            start=parse_time(match["slow_start"]), end=parse_time(match["slow_end"]), speed=float(match["speed"]),
            zoom=float(match["zoom"]) / 100 if match["zoom"] else 1.0,
        )
    return None


def parse_time(text: str) -> float:
    """The inverse of format_time, e.g. "0.00.24.8" -> 24.8."""
    hours, minutes, secs, *fraction = text.split(".")
    return int(hours) * 3600 + int(minutes) * 60 + int(secs) + (float(f"0.{fraction[0]}") if fraction else 0.0)


def format_time(seconds: float) -> str:
    """VidCoder's range format, e.g. 18 -> "0.00.18", 24.8 -> "0.00.24.8"."""
    centis = round(seconds * 100)
    hours, centis = divmod(centis, 360_000)
    minutes, centis = divmod(centis, 6_000)
    secs, centis = divmod(centis, 100)
    text = f"{hours}.{minutes:02d}.{secs:02d}"
    return f"{text}.{centis:02d}".rstrip("0") if centis else text


def preset_suffix(preset: encoder.Preset) -> str:
    """"" for the default preset, otherwise e.g. "MCC - x264" -> "x264" (matching the old VidCoder file names)."""
    if preset.name == encoder.DEFAULT_PRESET:
        return ""
    name = re.sub(r"^MCC\s*-\s*", "", preset.name)
    return re.sub(r"[^\w+]+", "-", name).strip("-")


def edit_stem(clip: str, preset: encoder.Preset, start: float, end: float, slowmo: encoder.SlowMo | None = None) -> str:
    """The file stem for an edit, in VidCoder's `{source}-{quality}-{range}` style, plus its slow-mo & preset if any."""
    stem = f"{clip}-{preset.quality_label}-{format_time(start)}-{format_time(end)}"
    if slowmo:
        stem += f"-slow-{format_time(slowmo.start)}-{format_time(slowmo.end)}-{slowmo.speed:g}x"
        if slowmo.zoom > 1:
            stem += f"-zoom-{round(slowmo.zoom * 100, 1):g}"
    return f"{stem}-{suffix}" if (suffix := preset_suffix(preset)) else stem


def clean_name(name: str) -> str:
    """A clip name with whitespace made hyphens and characters Windows doesn't allow removed."""
    name = INVALID_NAME_CHARS_RE.sub("", re.sub(r"\s+", "-", name.strip()))
    return name.strip(".-")


def is_unnamed(stem: str) -> bool:
    """Whether a clip still has NVIDIA's default name (e.g. "... 2026.09.29 - 22.09.48.123.DVR")."""
    return bool(UNNAMED_RE.search(stem))


####################################################################################################
# Finding clips


def list_originals() -> list[pathlib.Path]:
    """Original clips, newest first."""
    clips = [
        path for path in CLIPS_DIR.iterdir()
        if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES and ".partial" not in path.name and output_owner(path.stem) is None
    ]
    return sorted(clips, key=lambda path: path.stat().st_mtime, reverse=True)


def find_original(stem: str) -> pathlib.Path:
    """The original clip named `stem` (ignoring case), or FileNotFoundError."""
    for path in CLIPS_DIR.iterdir():
        if path.stem.lower() == stem.lower() and path.suffix.lower() in VIDEO_SUFFIXES and path.is_file():
            return path
    raise FileNotFoundError(f"No clip named {stem!r}")


def output_path(file_name: str) -> pathlib.Path:
    """Where an encode with this name belongs: AUTO_DIR for automatic ones, OUTPUT_DIR for edits."""
    owner = output_owner(pathlib.Path(file_name).stem)
    return (AUTO_DIR if owner and owner[1] == "auto" else OUTPUT_DIR) / file_name


def outputs_by_original() -> dict[str, list[pathlib.Path]]:
    """Encodes in OUTPUT_DIR & AUTO_DIR, keyed by their original's lower-cased stem."""
    outputs: dict[str, list[pathlib.Path]] = {}
    for folder in (OUTPUT_DIR, AUTO_DIR):
        if folder.is_dir():
            for path in folder.iterdir():
                if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES and ".partial" not in path.name:
                    if (owner := output_owner(path.stem)) and output_path(path.name).parent == folder:
                        outputs.setdefault(owner[0].lower(), []).append(path)
    return outputs


def move_stray_encodes() -> None:
    """Move encodes that aren't where output_path says (e.g. old VidCoder output next to the originals) there."""
    strays = [path for path in CLIPS_DIR.iterdir() if output_owner(path.stem)]
    if OUTPUT_DIR.is_dir():
        strays += [path for path in OUTPUT_DIR.iterdir() if output_path(path.name).parent != OUTPUT_DIR]
    for path in strays:
        if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES and ".partial" not in path.name:
            dest = output_path(path.name)
            if dest.exists():
                logger.warning("Not moving %s: already exists in %s", path.name, dest.parent.name)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                path.rename(dest)
                logger.info("Moved %s into %s", path.name, dest.parent.name)
            except PermissionError:
                pass  # Still being written / open elsewhere; try again next poll


####################################################################################################
# Probe & thumbnail caches

_probe_cache: dict[pathlib.Path, tuple[float, encoder.VideoInfo]] = {}
_probe_lock = threading.Lock()
_thumb_semaphore = threading.Semaphore(3)
_mixed_lock = threading.Lock()


def probe(path: pathlib.Path) -> encoder.VideoInfo:
    """ffprobe's details of a file, cached until the file changes."""
    mtime = path.stat().st_mtime
    with _probe_lock:
        if (cached := _probe_cache.get(path)) and cached[0] == mtime:
            return cached[1]
    info = encoder.probe(path)
    with _probe_lock:
        _probe_cache[path] = (mtime, info)
    return info


def thumbnail(stem: str) -> pathlib.Path:
    """A clip's thumbnail, made from near its end when it's missing or older than the clip."""
    source = find_original(stem)
    thumb = THUMB_DIR / f"{source.stem}.jpg"
    if not thumb.exists() or thumb.stat().st_mtime < source.stat().st_mtime:
        with _thumb_semaphore:
            # NVIDIA clips end on the moment that triggered the save, so grab a frame near the end
            encoder.make_thumbnail(source, thumb, at_seconds=max(probe(source).duration - 5, 0))
    return thumb


def playback_file(source: pathlib.Path) -> pathlib.Path:
    """What the browser should play for an original: the original itself, or for one with the mic on its own track, a
        cached copy with it mixed in (the browser only plays the first audio track)."""
    if (info := probe(source)).audio_tracks < 2:
        return source
    mixed = MIXED_DIR / f"{source.stem}.mp4"
    stat = source.stat()
    with _mixed_lock:
        if not mixed.exists() or mixed.stat().st_mtime_ns != stat.st_mtime_ns:  # Stamped with its clip's mtime when made
            prune_mixed()
            encoder.make_mixed_copy(source, mixed, info.audio_tracks)
            os.utime(mixed, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    return mixed


def forget_mixed(stem: str) -> None:
    """Drop a clip's mixed copy (remade on demand). One in use (being played, as when renaming the clip in the editor)
        stays until prune_mixed gets it, harmlessly: it's remade if another clip takes the name, since it's stamped with this
        clip's mtime."""
    for path in MIXED_DIR.glob(f"{glob_escape(stem)}.mp4"):
        with contextlib.suppress(OSError):
            path.unlink()


def prune_mixed() -> None:
    """Drop mixed copies left behind by clips renamed or deleted while they were playing."""
    originals = {path.stem.lower() for path in CLIPS_DIR.iterdir() if path.suffix.lower() in VIDEO_SUFFIXES}
    for path in MIXED_DIR.glob("*.mp4"):
        if path.stem.lower() not in originals:
            with contextlib.suppress(OSError):
                path.unlink()
                logger.info("Dropped the mixed copy of %s (no such clip any more)", path.stem)


####################################################################################################
# Preset suggestions


NO_CROP_PRESET = "MCC - No Crop"
UNSQUISH_PRESET = "MCC - Unsquish"
UNSQUISH_16_9_PRESET = "MCC - Unsquish (16:9)"
NORMALIZE_PRESET = "MCC - Normalize"
ASPECT_TOLERANCE = 0.02


def suggest_preset(clip: pathlib.Path, info: encoder.VideoInfo) -> str:
    """Pick a preset from the clip's shape (also used for the automatic encodes):
        - Below 1:1 (e.g. 1200x1920): the 32:9 game view squished horizontally -> "MCC - Unsquish"
        - 1920x1080: the 32:9 view squished to half width -> "MCC - Unsquish (16:9)"
        - 1902x990: the 32:9 view squished to 1902 wide (2026-11-01) -> "MCC - Normalize" (crops the middle half, scales
          it up to 2560x1440)
        - Other 16:9 (e.g. 2560x1440): a true 16:9 view, nothing to crop -> "MCC - No Crop"
        - Anything else (normally 5120x1440): crop the middle 16:9 -> "MCC"
    """
    aspect = info.width / info.height
    if aspect < 1:
        suggestion = UNSQUISH_PRESET
    elif (info.width, info.height) == (1920, 1080):
        suggestion = UNSQUISH_16_9_PRESET
    elif (info.width, info.height) == (1902, 990):
        suggestion = NORMALIZE_PRESET
    elif abs(aspect - 16 / 9) < ASPECT_TOLERANCE:
        suggestion = NO_CROP_PRESET
    else:
        suggestion = encoder.DEFAULT_PRESET
    if suggestion != encoder.DEFAULT_PRESET and suggestion not in {preset.name for preset in encoder.load_presets()}:
        logger.warning("Suggested preset %r doesn't exist in VidCoder, using %r", suggestion, encoder.DEFAULT_PRESET)
        return encoder.DEFAULT_PRESET
    return suggestion


####################################################################################################
# Persistent state (automatic encodes the watcher mustn't redo: ones that failed, so it doesn't retry them forever, &
# ones the user recycled)


class State(pydantic.BaseModel):
    """What the watcher must remember across restarts: automatic encodes that failed or were recycled, so it doesn't redo them."""
    failed_auto: dict[str, str] = {}  # Original file name -> error
    recycled_auto: set[str] = set()   # Original file names


def load_state() -> State:
    """The saved State, or a fresh one if there's none (or it can't be read)."""
    try:
        return State.model_validate_json(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return State()
    except Exception:
        logger.exception("Couldn't read %s, starting fresh", STATE_FILE)
        return State()


def save_state(state: State) -> None:
    """Never raises (it's called from the workers' error handling): a failure is logged, & the state is still kept in
        memory, so it's saved with the next change."""
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(state.model_dump_json(indent=2), encoding="utf-8")
    except OSError:
        logger.exception("Couldn't save %s", STATE_FILE)


####################################################################################################
# Jobs


class Job(pydantic.BaseModel):
    """A queued, running or finished job: an automatic encode, a manual edit, or a rename."""
    id: int
    kind: typing.Literal["auto", "edit", "rename"]
    clip: str  # Original's stem (updated if the clip is renamed while the job is queued)
    preset: str | None = None
    start: float | None = None
    end: float | None = None
    slowmo: encoder.SlowMo | None = None
    new_name: str | None = None
    status: typing.Literal["queued", "running", "done", "failed", "skipped", "cancelled"] = "queued"
    progress: float = 0.0  # Of the current pass
    attempt: int = 1       # Encoding pass (target-size encodes that come out too big are redone at a lower bitrate)
    gpu: int | None = None
    output: str | None = None
    error: str | None = None
    created_at: datetime.datetime = pydantic.Field(default_factory=datetime.datetime.now)
    finished_at: datetime.datetime | None = None


class ClipLibrary:
    """The job queue and its workers (one per ENCODER_SLOTS entry), plus the watcher that queues automatic encodes."""
    def __init__(self) -> None:
        """Starts with no jobs; the State is loaded from STATE_FILE."""
        self.jobs: dict[int, Job] = {}
        self.state = load_state()
        self._ids = itertools.count(1)
        self._queue: queue.PriorityQueue[tuple[int, float, int]] = queue.PriorityQueue()
        self._lock = threading.RLock()
        self._rename_lock = threading.Lock()               # Picking a free name & moving the files must not interleave
        self._busy: set[str] = set()                       # Lower-cased stems of clips with a running job
        self._deferred: list[tuple[int, float, int]] = []  # Queue entries waiting for their clip to be free

    # Queueing

    def _submit(self, job: Job, priority: int, order: float) -> Job:
        """Queue a job (lower `priority` first, then lower `order`), dropping the oldest finished jobs past JOB_HISTORY."""
        with self._lock:
            self.jobs[job.id] = job
            finished = [j for j in self.jobs.values() if j.status not in ("queued", "running")]
            for old in finished[: max(0, len(finished) - JOB_HISTORY)]:
                del self.jobs[old.id]
        self._queue.put((priority, order, job.id))
        return job

    def submit_auto(self, clip: pathlib.Path) -> Job:
        """Automatic encodes go behind manual jobs, newest clip first."""
        job = Job(id=next(self._ids), kind="auto", clip=clip.stem)  # Preset is picked by suggest_preset when it runs
        return self._submit(job, priority=1, order=-clip.stat().st_mtime)

    def submit_edit(
        self, clip: str, preset: str, start: float, end: float, new_name: str | None, slowmo: encoder.SlowMo | None = None,
    ) -> Job:
        """Queue a manual edit, ahead of the automatic encodes. Unknown presets & empty ranges raise right away."""
        encoder.get_preset(preset)  # Fail fast on unknown presets
        find_original(clip)
        if end - start <= 0.05:
            raise ValueError("The end time must be after the start time")
        if slowmo and slowmo.end - slowmo.start <= 0.05:
            raise ValueError("The slow-mo end time must be after its start time")
        job = Job(
            id=next(self._ids), kind="edit", clip=clip, preset=preset, start=start, end=end, slowmo=slowmo, new_name=new_name or None,
        )
        return self._submit(job, priority=0, order=job.id)

    def submit_rename(self, clip: str, new_name: str) -> Job:
        """Queue a rename of a clip & its encodes (as a job, so it waits for the clip's running job)."""
        find_original(clip)
        job = Job(id=next(self._ids), kind="rename", clip=clip, new_name=new_name)
        return self._submit(job, priority=0, order=job.id)

    def cancel(self, job_id: int) -> Job:
        """Cancel a job, if it hasn't started yet."""
        with self._lock:
            job = self.jobs[job_id]
            if job.status == "queued":
                job.status = "cancelled"
                job.finished_at = datetime.datetime.now()
            return job

    def active_jobs_by_clip(self) -> dict[str, Job]:
        """The running or next queued job for each clip (lower-cased stem)."""
        with self._lock:
            active = sorted((j for j in self.jobs.values() if j.status in ("queued", "running")), key=lambda j: j.status != "running")
            result: dict[str, Job] = {}
            for job in active:
                result.setdefault(job.clip.lower(), job)
            return result

    # Renaming

    def resolve_name(self, clip: str, name: str) -> str:
        """The stem a clip should get for a typed name: "Aimbot" -> "Aimbot-01" (or the next free number)."""
        name = clean_name(name)
        if not name:
            raise ValueError("Name is empty")
        taken = {path.stem.lower() for path in list_originals()} - {clip.lower()}
        if NUMBERED_RE.search(name):
            if name.lower() in taken:
                raise ValueError(f"There's already a clip named {name}")
            return name
        if re.fullmatch(re.escape(name) + NUMBERED_RE.pattern, clip, re.IGNORECASE):
            return clip  # Already named this
        for number in itertools.count(1):
            candidate = f"{name}-{number:02d}"
            if candidate.lower() not in taken:
                return candidate
        raise AssertionError

    def rename(self, clip: str, name: str) -> str:
        """Rename a clip and all its encodes. Only call from a worker running a job for this clip."""
        with self._rename_lock:
            return self._rename(clip, name)

    def _rename(self, clip: str, name: str) -> str:
        """Rename a clip with its encodes & thumbnail, updating its jobs and its State entries. Returns the new stem."""
        source = find_original(clip)
        new_stem = self.resolve_name(source.stem, name)
        if new_stem == source.stem:
            return new_stem

        moves = [(source, source.with_name(new_stem + source.suffix))]
        for output in outputs_by_original().get(source.stem.lower(), []):
            moves.append((output, output.with_name(new_stem + output.name[len(source.stem):])))
        if old_thumb := next(THUMB_DIR.glob(f"{glob_escape(source.stem)}.jpg"), None):
            moves.append((old_thumb, THUMB_DIR / f"{new_stem}.jpg"))

        for old, new in moves:
            if new.exists() and new.resolve() != old.resolve():
                raise FileExistsError(f"{new.name} already exists")
        for old, new in moves:
            rename_with_retry(old, new)
            logger.info("Renamed %s -> %s", old.name, new.name)
        forget_mixed(source.stem)

        with self._lock:
            for job in self.jobs.values():
                if job.clip.lower() == source.stem.lower():
                    job.clip = new_stem
            if source.stem.lower() in self._busy:
                self._busy.remove(source.stem.lower())
                self._busy.add(new_stem.lower())
            if error := self.state.failed_auto.pop(source.name, None):
                self.state.failed_auto[moves[0][1].name] = error
                save_state(self.state)
            if source.name in self.state.recycled_auto:
                self.state.recycled_auto.remove(source.name)
                self.state.recycled_auto.add(moves[0][1].name)
                save_state(self.state)
        return new_stem

    # Deleting

    def _claim(self, key: str) -> None:
        """Hold a clip (lower-cased stem) with no jobs while its files are moved; release it with _release."""
        with self._lock:
            if key in self.active_jobs_by_clip():
                raise ValueError("The clip has jobs queued or running: wait for them (or cancel them) first")
            self._busy.add(key)  # Workers hold off on anything queued for it meanwhile

    def _release(self, key: str) -> None:
        """Free a held clip, requeueing the jobs that were waiting for it."""
        with self._lock:
            self._busy.discard(key)
            for deferred in self._deferred:
                self._queue.put(deferred)
            self._deferred.clear()

    def recycle_output(self, clip: str, file_name: str) -> None:
        """Move one of a clip's encodes to the Recycle Bin."""
        source = find_original(clip)
        key = source.stem.lower()
        path = next((p for p in outputs_by_original().get(key, []) if p.name.lower() == file_name.lower()), None)
        if path is None:
            raise FileNotFoundError(f"{source.stem} has no encode named {file_name}")
        auto = output_owner(path.stem)[1] == "auto"  # type: ignore[index]  # It's one of the clip's outputs
        self._claim(key)
        try:
            if auto:
                # Before it goes, so the watcher doesn't make a fresh one meanwhile
                with self._lock:
                    self.state.recycled_auto.add(source.name)
                    save_state(self.state)
            try:
                recycle(path)
            except OSError:
                if auto:
                    with self._lock:
                        self.state.recycled_auto.discard(source.name)
                        save_state(self.state)
                raise
            logger.info("Moved %s to the Recycle Bin", path.name)
        finally:
            self._release(key)

    def delete(self, clip: str) -> list[str]:
        """Move a clip and all its encodes to the Recycle Bin. Returns the recycled file names."""
        source = find_original(clip)
        key = source.stem.lower()
        self._claim(key)
        try:
            # The original goes first: if it can't be moved nothing is lost, and once it's gone the watcher won't queue
            # a fresh automatic encode for a clip whose encodes are disappearing
            recycled = []
            for path in [source, *outputs_by_original().get(key, [])]:
                recycle(path)
                recycled.append(path.name)
                logger.info("Moved %s to the Recycle Bin", path.name)
            for thumb in THUMB_DIR.glob(f"{glob_escape(source.stem)}.jpg"):
                thumb.unlink()
            forget_mixed(source.stem)
            with self._lock:
                if self.state.failed_auto.pop(source.name, None) or source.name in self.state.recycled_auto:
                    self.state.recycled_auto.discard(source.name)
                    save_state(self.state)
            return recycled
        finally:
            self._release(key)

    # Worker

    def run_worker(self, stop_event: threading.Event, gpu: int | None = None) -> None:
        """Run queued jobs on `gpu` until `stop_event` is set, holding back ones whose clip already has a job running."""
        logger.info("Encode worker started on GPU %s", gpu)
        while not stop_event.is_set():
            try:
                entry = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            with self._lock:
                job = self.jobs.get(entry[2])
                if job is None or job.status != "queued":
                    continue
                if job.clip.lower() in self._busy:
                    self._deferred.append(entry)  # Requeued once the clip's current job finishes
                    continue
                self._busy.add(job.clip.lower())
                job.status = "running"
                job.gpu = gpu
            try:
                self._run(job)
                if job.status == "running":
                    job.status = "done"
            except Exception as error:
                logger.exception("Job %d (%s %s) failed", job.id, job.kind, job.clip)
                job.status = "failed"
                job.error = str(error)
                if job.kind == "auto":
                    with self._lock:
                        try:
                            self.state.failed_auto[find_original(job.clip).name] = str(error)
                            save_state(self.state)
                        except FileNotFoundError:
                            pass
            job.progress = 1.0 if job.status == "done" else job.progress
            job.finished_at = datetime.datetime.now()
            with self._lock:
                self._busy.discard(job.clip.lower())
                for deferred in self._deferred:
                    self._queue.put(deferred)
                self._deferred.clear()

    def _run(self, job: Job) -> None:
        """Do one job: a rename, or an encode (renaming the clip first if the job gives a name)."""
        def on_progress(fraction: float, attempt: int) -> None:
            """Show the encode's progress on the job."""
            job.progress, job.attempt = fraction, attempt

        if job.kind == "rename":
            job.clip = job.output = self.rename(job.clip, job.new_name or "")
            return

        if job.new_name:
            job.clip = self.rename(job.clip, job.new_name)
        source = find_original(job.clip)
        if job.kind == "auto":
            job.preset = suggest_preset(source, probe(source))
        preset = encoder.get_preset(job.preset or encoder.DEFAULT_PRESET)
        job.gpu = encoder.gpu_for(preset, job.gpu)  # In case a preset's encoder needs another GPU

        if job.kind == "auto":
            dest = output_path(f"{source.stem}{AUTO_TAIL}{preset.extension}")
            if dest.exists():
                job.status = "skipped"
                return
            encoder.encode(source, dest, preset, progress=on_progress, gpu=job.gpu)
            with self._lock:
                if self.state.failed_auto.pop(source.name, None):
                    save_state(self.state)
        else:
            assert job.start is not None and job.end is not None
            dest = output_path(f"{edit_stem(source.stem, preset, job.start, job.end, job.slowmo)}{preset.extension}")
            encoder.encode(source, dest, preset, start=job.start, end=job.end, progress=on_progress, gpu=job.gpu, slowmo=job.slowmo)
        job.output = dest.name

    # Watcher

    def run_watcher(self, stop_event: threading.Event) -> None:
        """Check for new clips every POLL_INTERVAL seconds until `stop_event` is set."""
        logger.info("Watching %s", CLIPS_DIR)
        sizes: dict[pathlib.Path, int] = {}
        while not stop_event.is_set():
            try:
                self._scan(sizes)
            except Exception:
                logger.exception("Scan failed")
            stop_event.wait(POLL_INTERVAL)

    def _scan(self, sizes: dict[pathlib.Path, int]) -> None:
        """Queue an automatic encode of each clip that has none (nor a failed or recycled one) once it's fully written. `sizes` holds
            the sizes seen last poll."""
        move_stray_encodes()
        outputs = outputs_by_original()
        active = self.active_jobs_by_clip()
        now = time.time()
        for clip in list_originals():
            key = clip.stem.lower()
            if key in outputs or key in active or clip.name in self.state.failed_auto or clip.name in self.state.recycled_auto:
                continue
            stat = clip.stat()
            previous_size, sizes[clip] = sizes.get(clip), stat.st_size
            if now - stat.st_mtime < STABLE_SECONDS or previous_size != stat.st_size:
                continue  # Still being written (or first sighting): check again next poll
            logger.info("Queueing automatic encode of %s", clip.name)
            self.submit_auto(clip)

    def retry_auto(self, clip: str) -> Job:
        """Queue a clip's automatic encode again, clearing any record of it failing or being recycled."""
        source = find_original(clip)
        with self._lock:
            if self.state.failed_auto.pop(source.name, None) or source.name in self.state.recycled_auto:
                self.state.recycled_auto.discard(source.name)
                save_state(self.state)
        return self.submit_auto(source)


def glob_escape(text: str) -> str:
    """`text` with glob wildcards escaped, to match file names literally."""
    return re.sub(r"([\[\]*?])", r"[\1]", text)


def rename_with_retry(old: pathlib.Path, new: pathlib.Path) -> None:
    """Windows won't rename a file something has open (e.g. the browser streaming it), so keep trying for a bit."""
    deadline = time.monotonic() + RENAME_TIMEOUT
    while True:
        try:
            old.rename(new)
            return
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


class _FileOperation(ctypes.Structure):
    """SHFILEOPSTRUCTW"""
    _fields_ = [
        ("hwnd", ctypes.wintypes.HWND), ("wFunc", ctypes.wintypes.UINT), ("pFrom", ctypes.c_void_p), ("pTo", ctypes.c_void_p),
        ("fFlags", ctypes.wintypes.WORD), ("fAnyOperationsAborted", ctypes.wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.wintypes.LPCWSTR),
    ]


FO_DELETE = 3

# Silent & undoable, but still warn (rather than silently delete for good) if a file is too big for the Recycle Bin
RECYCLE_FLAGS = 0x0004 | 0x0010 | 0x0040 | 0x0400 | 0x4000  # SILENT | NOCONFIRMATION | ALLOWUNDO | NOERRORUI | WANTNUKEWARNING


def recycle(path: pathlib.Path) -> None:
    """Move a file to the Recycle Bin, retrying for a bit while something has it open (like `rename_with_retry`)."""
    if not path.exists():
        raise FileNotFoundError(f"{path.name} doesn't exist")
    paths = ctypes.create_unicode_buffer(f"{path.resolve()}\0")  # A double-null-terminated list of one path
    deadline = time.monotonic() + RENAME_TIMEOUT
    while True:
        operation = _FileOperation(wFunc=FO_DELETE, pFrom=ctypes.addressof(paths), fFlags=RECYCLE_FLAGS)
        result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
        if operation.fAnyOperationsAborted:
            raise OSError(f"Moving {path.name} to the Recycle Bin was cancelled")
        if result == 0 and not path.exists():
            return
        if time.monotonic() > deadline:
            raise OSError(f"Couldn't move {path.name} to the Recycle Bin (error {result:#x}): is it open somewhere?")
        time.sleep(0.5)


def start_in_background(library: ClipLibrary) -> threading.Event:
    """Start the encode workers & folder watcher in daemon threads; set the returned event to stop them."""
    stop_event = threading.Event()
    for index, gpu in enumerate(ENCODER_SLOTS):
        threading.Thread(target=library.run_worker, args=(stop_event, gpu), name=f"clip-worker-{index}", daemon=True).start()
    threading.Thread(target=library.run_watcher, args=(stop_event,), name="clip-watcher", daemon=True).start()
    return stop_event
