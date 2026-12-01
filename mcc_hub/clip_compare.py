"""Test encodes of whole originals at a few quality levels, to compare by eye against the original (the Compare page).

Each one is `COMPARE_DIR/<clip>.<variant>.mp4` (video only: the page plays the original's audio),
  with its VMAF against the original in a `.json` beside it.
All are on the GPU (the user doesn't want to wait for CPU encodes): NVENC AV1 at a ladder of quality levels.
Encodes run one at a time in a thread of their own, separate from the clip encode queue,
  and can be watched while their VMAF is still being measured.
"""

# Delay annotations evaluation to allow forward references
from __future__ import annotations

# Standard
import logging
import pathlib
import queue
import re
import subprocess
import threading
import time
import typing

# Third-party
import pydantic

# Local
from . import clip_encoder as encoder
from . import clip_library as clips

logger = logging.getLogger("clip_compare")

COMPARE_DIR = clips.CLIPS_DIR / "Compare"
GOP = ["-g", "120"]  # 2 s between keyframes (vs the originals' 0.5 s), so seeking stays quick
NVENC = ["-c:v", "av1_nvenc", "-preset", "p7", "-tune", "hq", "-spatial-aq", "1", "-temporal-aq", "1", "-bf", "4",
         "-rc-lookahead", "32", "-multipass", "fullres", "-rc", "vbr", "-b:v", "0", *GOP]
VMAF_SUBSAMPLE = 5  # Score every 5th frame: ~5x faster, and within ~0.1 of scoring them all


class Variant(pydantic.BaseModel):
    """A test encode setting: its key (in the file name), its label & note on the page, and its ffmpeg args."""
    key: str
    label: str
    args: list[str]
    note: str


# Higher CQ = smaller & worse (AV1 NVENC takes 1-63)
# On We-Suck-01, CQ 42 was ~26% of the original, CQ 48 ~15%
VARIANTS = {variant.key: variant for variant in (
    Variant(key=f"nvenc-cq{cq}", label=f"NVENC AV1 CQ {cq}", args=[*NVENC, "-cq", str(cq)], note="RTX 4090, slowest preset · ~30 s")
    for cq in (30, 36, 42, 48, 54)
)}


class CompareEncode(pydantic.BaseModel):
    """The state of one test encode of a clip, as the Compare page shows it."""
    variant: str
    status: typing.Literal["missing", "queued", "encoding", "done", "failed"]
    file_name: str | None = None  # Under /media/compare/
    size_mb: float | None = None
    vmaf: float | None = None
    scoring: bool = False  # Done, & its VMAF is being measured
    progress: float = 0    # 0-1 while encoding
    error: str | None = None


class Score(pydantic.BaseModel):
    """A test encode's VMAF score, saved in a `.json` beside it."""
    vmaf: float
    encode_seconds: int | None = None  # How long the encode took (None when an existing encode was only scored)


def encode_path(original: pathlib.Path, variant: str) -> pathlib.Path:
    """Where a clip's test encode with `variant` goes."""
    return COMPARE_DIR / f"{original.stem}.{variant}.mp4"


def media_path(file_name: str) -> pathlib.Path | None:
    """The encode a /media/compare/ name refers to, if it exists."""
    path = (COMPARE_DIR / file_name).resolve()
    return path if path.parent == COMPARE_DIR.resolve() and path.is_file() else None


def vmaf(path: pathlib.Path, original: pathlib.Path) -> float:
    """VMAF of an encode against its original, pairing frames by index."""
    pair = "settb=1001/60000,setpts=N,format=yuv420p"
    graph = f"[0:v]{pair}[dist];[1:v]{pair}[ref];[dist][ref]libvmaf=n_threads=28:n_subsample={VMAF_SUBSAMPLE}"
    result = subprocess.run(
        [encoder.FFMPEG, "-hide_banner", "-i", str(path), "-i", str(original), "-lavfi", graph, "-f", "null", "-"],
        capture_output=True, text=True, creationflags=encoder.NO_WINDOW,
    )
    scores = re.findall(r"VMAF score: ([\d.]+)", result.stderr)
    if not scores:
        raise RuntimeError(f"VMAF failed: {result.stderr.strip()[-300:]}")
    return round(float(scores[-1]), 2)


class Comparer:
    """Queues & runs the test encodes, and reports each clip's."""

    def __init__(self) -> None:
        """Starts with nothing queued; `start` runs the worker."""
        self.lock = threading.Lock()
        self.queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self.active: dict[tuple[str, str], CompareEncode] = {}  # Queued or running, keyed by (lower-cased stem, variant)
        self.failed: dict[tuple[str, str], str] = {}

    def start(self, stop_event: threading.Event) -> None:
        """Run the worker in a daemon thread until `stop_event` is set."""
        threading.Thread(target=self.run_worker, args=(stop_event,), name="compare-worker", daemon=True).start()

    def encodes(self, original: pathlib.Path) -> list[CompareEncode]:
        """Every variant's test encode of `original`: queued, running, done or failed, or missing."""
        found = []
        for key, variant in VARIANTS.items():
            with self.lock:
                active = self.active.get((original.stem.lower(), key))
            path = encode_path(original, key)
            if active and active.status != "done":
                found.append(active.model_copy())
            elif path.is_file():
                score = path.with_suffix(".json")
                found.append(CompareEncode(
                    variant=key, status="done", file_name=path.name, size_mb=round(path.stat().st_size / encoder.MIB, 2),
                    vmaf=Score.model_validate_json(score.read_bytes()).vmaf if score.is_file() else None, scoring=active is not None,
                ))
            elif error := self.failed.get((original.stem.lower(), key)):
                found.append(CompareEncode(variant=key, status="failed", error=error))
            else:
                found.append(CompareEncode(variant=key, status="missing"))
        return found

    def clips_with_encodes(self) -> dict[str, list[str]]:
        """Lower-cased stems of originals with any finished test encode, & which variants."""
        done: dict[str, list[str]] = {}
        names = [path.name for path in COMPARE_DIR.glob("*.mp4") if ".partial" not in path.name] if COMPARE_DIR.is_dir() else []
        for name in names:
            stem, variant, _ = name.rsplit(".", 2)
            if variant in VARIANTS:
                done.setdefault(stem.lower(), []).append(variant)
        return done

    def add(self, original: pathlib.Path, variant: str) -> None:
        """Queue a test encode, unless it's already queued or done (one without a score is only scored)."""
        key = (original.stem.lower(), variant)
        with self.lock:
            if key in self.active or encode_path(original, variant).with_suffix(".json").is_file():
                return  # Already queued, or done (an encode without a VMAF score only gets scored)
            self.failed.pop(key, None)
            self.active[key] = CompareEncode(variant=variant, status="queued")
        self.queue.put((original.stem, variant))

    def recycle(self, original: pathlib.Path, variant: str) -> None:
        """Move a test encode to the Recycle Bin, and delete its score."""
        path = encode_path(original, variant)
        clips.recycle(path)
        path.with_suffix(".json").unlink(missing_ok=True)

    def run_worker(self, stop_event: threading.Event) -> None:
        """Encode & score queued test encodes one at a time until `stop_event` is set, keeping each failure's error."""
        while not stop_event.is_set():
            try:
                stem, variant = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            key = (stem.lower(), variant)
            try:
                self.encode(clips.find_original(stem), VARIANTS[variant], self.active[key])
            except Exception as error:
                logger.exception("Test encode %s of %s failed", variant, stem)
                self.failed[key] = str(error)
            finally:
                with self.lock:
                    self.active.pop(key, None)

    def encode(self, original: pathlib.Path, variant: Variant, status: CompareEncode) -> None:
        """Make one test encode (into a `.partial` file first), then score it. An existing one is only scored."""
        dest = encode_path(original, variant.key)
        partial = dest.with_name(f"{original.stem}.{variant.key}.partial.mp4")
        COMPARE_DIR.mkdir(parents=True, exist_ok=True)
        if dest.is_file():
            return self.score(dest, original, variant, status, None)
        duration = encoder.probe(original).duration
        started = time.monotonic()
        status.status = "encoding"
        command = [
            encoder.FFMPEG, "-hide_banner", "-v", "error", "-y", "-hwaccel", "cuda", "-i", str(original),
            *variant.args,
            # The original's exact frame timestamps, so the page can pair frames by time
            #   (by default the encoder rounds them to its nominal 240 fps, up to 4 ms off)
            "-an", "-fps_mode", "passthrough", "-enc_time_base:v", "demux", "-video_track_timescale", "90000",
            "-progress", "pipe:1", "-nostats", str(partial),
        ]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   creationflags=encoder.NO_WINDOW)  # Below normal priority & off the first cores, via limit_cpu
        for line in process.stdout:
            if line.startswith("out_time_us=") and line.strip().split("=")[1].isdigit():
                status.progress = min(int(line.strip().split("=")[1]) / 1e6 / duration, 1)
        if process.wait():
            partial.unlink(missing_ok=True)
            raise RuntimeError(f"ffmpeg failed: {process.stderr.read().strip()[-300:]}")
        partial.rename(dest)
        self.score(dest, original, variant, status, time.monotonic() - started)

    def score(self, path: pathlib.Path, original: pathlib.Path, variant: Variant, status: CompareEncode,
              encode_seconds: float | None) -> None:
        """Measure an encode's VMAF against the original and save it, with how long the encode took."""
        status.status = "done"  # Watchable already: the page shows it, with "Measuring VMAF…"
        score = vmaf(path, original)
        result = Score(vmaf=score, encode_seconds=round(encode_seconds) if encode_seconds else None)
        path.with_suffix(".json").write_text(result.model_dump_json(exclude_none=True))
        logger.info("Test encode %s of %s: %.1f MiB, VMAF %.2f", variant.key, original.name,
                    path.stat().st_size / encoder.MIB, score)
