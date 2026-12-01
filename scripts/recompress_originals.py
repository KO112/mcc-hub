"""Re-encode the 5120x1440 originals to save space: the middle 2560x1440 (the "MCC" preset's crop), SVT-AV1 CRF 42.

Each original gets a copy with the same name & modified time in `CLIPS_DIR/Compressed` (the app ignores subfolders);
the originals are left alone. Files already in `Compressed` are skipped, so this is a queue that can be stopped and
re-run: `--limit 3` encodes the next 3 and stops.

    python scripts/recompress_originals.py [--limit N] [--jobs N]
"""

import argparse
import concurrent.futures
import logging
import os
import pathlib
import subprocess
import sys
import time

APP_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))  # The app's modules

import clip_encoder as encoder
import clip_library as clips

OUT_DIR = clips.CLIPS_DIR / "Compressed"
SOURCE_SIZE = (5120, 1440)
CROP = "crop=2560:1440:1280:0"
VIDEO_ARGS = ["-c:v", "libsvtav1", "-preset", "4", "-crf", "42", "-pix_fmt", "yuv420p10le"]

logger = logging.getLogger("recompress")


def stream_types(path: pathlib.Path) -> list[str]:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True, creationflags=encoder.NO_WINDOW,
    )
    return result.stdout.split()


def recompress(source: pathlib.Path) -> None:
    dest = OUT_DIR / source.name
    partial = dest.with_name(f"{dest.stem}.partial{dest.suffix}")
    started = time.monotonic()
    command = [
        "ffmpeg", "-hide_banner", "-v", "error", "-y", "-hwaccel", "cuda", "-i", str(source),
        "-map", "0", "-map_metadata", "0", "-vf", CROP, *VIDEO_ARGS, "-c:a", "copy",
        "-fps_mode", "passthrough", "-movflags", "+faststart", str(partial),
    ]
    result = subprocess.run(command, capture_output=True, text=True, creationflags=encoder.NO_WINDOW)  # Below normal priority via limit_cpu
    if result.returncode:
        partial.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed: {result.stderr.strip()[-500:]}")

    # Check the copy before keeping it: same streams, same length, the cropped size
    before, after = encoder.probe(source), encoder.probe(partial)
    problems = []
    if stream_types(partial) != stream_types(source):
        problems.append(f"streams {stream_types(partial)} vs {stream_types(source)}")
    if abs(after.duration - before.duration) > 0.1:
        problems.append(f"duration {after.duration:.2f} s vs {before.duration:.2f} s")
    if (after.width, after.height) != (2560, 1440):
        problems.append(f"size {after.width}x{after.height}")
    if problems:
        partial.unlink(missing_ok=True)
        raise RuntimeError("; ".join(problems))

    stat = source.stat()
    os.utime(partial, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    partial.rename(dest)
    size = dest.stat().st_size
    logger.info(
        "%s: %.0f MiB -> %.0f MiB (%.0f%%) in %.0f s", source.name, stat.st_size / encoder.MIB, size / encoder.MIB,
        size * 100 / stat.st_size, time.monotonic() - started,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit", type=int, help="Stop after this many encodes")
    parser.add_argument("--jobs", type=int, default=2, help="Encodes to run at once")
    args = parser.parse_args()
    encoder.limit_cpu()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S",
        handlers=[logging.StreamHandler(), logging.FileHandler(APP_DIR / "data" / "logs" / "recompress_originals.log", encoding="utf-8")],
    )

    OUT_DIR.mkdir(exist_ok=True)
    for stale in OUT_DIR.glob("*.partial.*"):  # Left by an interrupted run
        stale.unlink()
    todo, skipped = [], 0
    for source in clips.list_originals():
        if (OUT_DIR / source.name).exists():
            continue
        info = encoder.probe(source)
        if (info.width, info.height) == SOURCE_SIZE:
            todo.append(source)
        else:
            skipped += 1
    remaining = len(todo)
    if args.limit is not None:
        todo = todo[:args.limit]
    logger.info("%d to encode (of %d left; %d not 5120x1440, skipped)", len(todo), remaining, skipped)

    failed = 0
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        futures = {pool.submit(recompress, source): source for source in todo}
        for future in concurrent.futures.as_completed(futures):
            if error := future.exception():
                failed += 1
                logger.error("%s: %s", futures[future].name, error)
    logger.info("Done: %d encoded, %d failed, %d left", len(todo) - failed, failed, remaining - len(todo) + failed)


if __name__ == "__main__":
    main()
