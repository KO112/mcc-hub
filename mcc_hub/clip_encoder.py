"""Encode MCC clips with ffmpeg, using the encoding presets set up in VidCoder.

Presets are read live from VidCoder's database (`%APPDATA%\\VidCoder\\VidCoder.sqlite`, table `presetsJson`),
  so tweaking a preset in VidCoder changes what this produces.
Only the settings the MCC presets actually use are translated
  (crop, sizing, video encoder/preset/options/rate control, audio encodings, container).
"""

# Delay annotations evaluation to allow forward references
from __future__ import annotations

# Standard
import functools
import logging
import math
import os
import pathlib
import shutil
import sqlite3
import subprocess
import tempfile
import time
import typing

# External
import psutil
import pydantic
import pydantic.alias_generators

# Internal
from . import paths

logger = logging.getLogger("clip_encoder")

VIDCODER_DB = pathlib.Path(os.environ["APPDATA"]) / "VidCoder" / "VidCoder.sqlite"
DEFAULT_PRESET = "MCC"

MIB = 1024 * 1024

# Discord's upload limit: "20 MiB for all users" (20,971,520 bytes, per docs.discord.com/developers/reference, Oct 2026),
#   what Explorer calls 20 MB
# Target-size encodes are redone until they're under it
SIZE_LIMIT_MB = 20.0
MAX_SIZE_ATTEMPTS = 6

# What to aim for, relative to the preset's target, by clip length: (up to this many seconds, MiB to add)
# AV1 NVENC overshoots short clips (~+10% under 6 s, up to +18%) and undershoots longer ones by ~1-3%
#   (measured on 90 edits at 1440p / 19 MiB, 2026-10-30)
# Tuned for the biggest files that still need a retry on at most 10% of encodes (medians ~19 MiB)
TARGET_OFFSETS_MB = ((4.0, -1.7), (6.0, -1.0), (9.0, -0.2), (15.0, 0.5), (math.inf, 0.3))

# Each retry aims this much lower, or as many of these lower as the last attempt's overshoot says it'll take
RETRY_STEP_MB = 0.5

# Every target-size encode's attempts, to check how often the preset's target needs a retry (aim: at most 10%)
SIZE_LOG = paths.DATA_DIR / "encode_sizes.jsonl"

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Don't flash console windows when running under pythonw

CPU_CORES_FREE = 2  # Cores that CPU-heavy work leaves alone, so the rest of the computer stays responsive


def limit_cpu() -> None:
    """Keep this process, and every ffmpeg it starts (they inherit both), off the first CPU_CORES_FREE cores and at below normal priority,
          so anything interactive gets the CPU first."""
    logical = psutil.cpu_count()
    per_core = logical // (psutil.cpu_count(logical=False) or logical)  # Windows numbers a core's 2 threads next to each other
    process = psutil.Process()
    process.cpu_affinity(list(range(CPU_CORES_FREE * per_core, logical)))
    process.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)


def find_tool(name: str) -> str:
    """ffmpeg/ffprobe from PATH, falling back to the winget install (PATH changes only reach new logins)."""
    if found := shutil.which(name):
        return found
    packages = pathlib.Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "WinGet" / "Packages"
    for candidate in sorted(packages.glob(f"Gyan.FFmpeg*/*/bin/{name}.exe"), reverse=True):
        return str(candidate)
    raise FileNotFoundError(f"{name} not found (install with `winget install Gyan.FFmpeg`)")


FFMPEG = find_tool("ffmpeg")
FFPROBE = find_tool("ffprobe")


####################################################################################################
# Presets


class VidCoderModel(pydantic.BaseModel):
    """Part of a preset as VidCoder stores it: PascalCase keys (`video_encoder` reads "VideoEncoder"),
          and only the settings the MCC presets use (the rest are ignored).
        Nulls count as unset, so the defaults apply."""
    model_config = pydantic.ConfigDict(alias_generator=pydantic.alias_generators.to_pascal, populate_by_name=True)

    @pydantic.model_validator(mode="before")
    @classmethod
    def drop_nulls(cls, data: typing.Any) -> typing.Any:
        """Leave out null values, so the field defaults apply instead."""
        return {key: value for key, value in data.items() if value is not None} if isinstance(data, dict) else data


class Cropping(VidCoderModel):
    """Source pixels to remove from each side."""
    top: int = 0
    bottom: int = 0
    left: int = 0
    right: int = 0


class AudioEncoding(VidCoderModel):
    """One audio track a preset outputs."""
    input_number: int = 0  # 1-based source track (0 = the first)
    encoder: str = "av_aac"
    bitrate: int = 0       # kbps (0 = the encoder's default)
    mixdown: str = ""
    sample_rate_raw: int = 0
    gain: float = 0        # dB

    @property
    def track(self) -> int:
        """The 0-based source track."""
        return max(self.input_number - 1, 0)


class VidCoderProfile(VidCoderModel):
    """A preset's encoding settings (VidCoder's EncodingProfile)."""
    video_encoder: str = ""
    video_encode_rate_type: str = ""  # "TargetSize", "AverageBitrate", or anything else for constant quality
    target_size: float = 0            # MiB
    video_bitrate: int = 0            # kbps
    quality: float = 22
    video_preset: str = ""
    video_options: str = ""           # e.g. "bframes=16:rc-lookahead=120"
    container_name: str = ""
    sizing_mode: str = "Automatic"
    width: int = 0                    # The size limit (0 = none), or the exact size when sizing_mode is "Manual"
    height: int = 0
    scaling_mode: str = "DownscaleOnly"
    cropping_type: str = ""
    cropping: Cropping = pydantic.Field(default_factory=Cropping)
    framerate: float = 0              # 0 = the source's
    audio_encodings: list[AudioEncoding] = []

    @property
    def ffmpeg_encoder(self) -> str:
        """ffmpeg's name for the video encoder (HEVC NVENC for any VidCoder doesn't map)."""
        return VIDEO_ENCODERS.get(self.video_encoder, "hevc_nvenc")

    @property
    def crop(self) -> Cropping:
        """The crop to apply: only custom crops are supported."""
        return self.cropping if self.cropping_type == "Custom" else Cropping()


class Preset(VidCoderModel):
    """A VidCoder preset, as stored in its database."""
    name: str
    is_built_in: bool = False
    is_queue: bool = False
    profile: VidCoderProfile = pydantic.Field(alias="EncodingProfile")

    @property
    def target_size_mb(self) -> float | None:
        """The size to aim for in MiB, for a target-size preset."""
        if self.profile.video_encode_rate_type == "TargetSize":
            return self.profile.target_size or None
        return None

    @property
    def quality_label(self) -> str:
        """What VidCoder's `{quality}` file name token expands to, e.g. "8.5" for an 8.5 MiB target size."""
        rate_type = self.profile.video_encode_rate_type
        if rate_type == "TargetSize":
            return f"{self.profile.target_size:g}"
        if rate_type == "AverageBitrate":
            return f"{self.profile.video_bitrate}kbps"
        return f"q{self.profile.quality:g}"

    @property
    def extension(self) -> str:
        """The output file's extension, from the preset's container."""
        return ".mkv" if self.profile.container_name == "av_mkv" else ".mp4"


def load_presets() -> list[Preset]:
    """User-made (non built-in) VidCoder presets, in VidCoder's order. Ones that can't be read are logged & left out."""
    with sqlite3.connect(f"file:{VIDCODER_DB.as_posix()}?mode=ro", uri=True) as db:
        rows = db.execute("SELECT json FROM presetsJson").fetchall()
    presets = []
    for (raw,) in rows:
        try:
            preset = Preset.model_validate_json(raw)
        except pydantic.ValidationError as error:
            logger.warning("Skipping a VidCoder preset that can't be read: %s", error)
            continue
        if not preset.is_built_in and not preset.is_queue:
            presets.append(preset)
    return presets


def get_preset(name: str) -> Preset:
    """The user-made VidCoder preset called `name` (raises KeyError if there isn't one)."""
    for preset in load_presets():
        if preset.name == name:
            return preset
    raise KeyError(f"No VidCoder preset named {name!r}")


####################################################################################################
# Probing


class VideoInfo(pydantic.BaseModel):
    """What ffprobe says about a video file."""
    duration: float
    width: int
    height: int
    fps: float
    video_codec: str
    audio_tracks: int = 1  # Some clips have the mic on a second track (see MIC_MIX)


class SlowMo(pydantic.BaseModel):
    """A range of the source replayed in slow motion after the main range, with its audio slowed (& pitched down) to match,
          optionally magnified on the middle of the frame."""
    start: float = pydantic.Field(ge=0)
    end: float = pydantic.Field(gt=0)
    speed: float = pydantic.Field(ge=0.1)           # e.g. 0.5 = half speed, twice as long (over 1 speeds it up instead)
    zoom: float = pydantic.Field(1.0, ge=1, le=10)  # e.g. 2.5 = the middle 1/2.5 of the preset's frame, scaled up to fill it

    @property
    def duration(self) -> float:
        """How long it plays for, once slowed down."""
        return (self.end - self.start) / self.speed


class ProbeStream(pydantic.BaseModel):
    """One stream in ffprobe's JSON output, with only the entries asked for (ffprobe gives some numbers as strings)."""
    codec_type: str = ""
    codec_name: str | None = None
    width: int | None = None
    height: int | None = None
    avg_frame_rate: str = "0/1"
    sample_rate: int = 48000

    @property
    def fps(self) -> float:
        """The average frame rate, from ffprobe's fraction (e.g. "60000/1001"), or 0 if unknown."""
        num, _, den = self.avg_frame_rate.partition("/")
        return float(num) / float(den or 1) if float(den or 1) else 0.0


class ProbeFormat(pydantic.BaseModel):
    """The container's details in ffprobe's output."""
    duration: float | None = None


class ProbeResult(pydantic.BaseModel):
    """ffprobe's JSON output."""
    streams: list[ProbeStream] = []
    format: ProbeFormat = pydantic.Field(default_factory=ProbeFormat)


def run_ffprobe(path: pathlib.Path, *args: str) -> ProbeResult:
    """Run ffprobe on `path` with `args` (which entries to show), and parse its JSON output."""
    result = subprocess.run(
        [FFPROBE, "-v", "error", *args, "-of", "json", str(path)], capture_output=True, text=True, check=True, creationflags=NO_WINDOW,
    )
    return ProbeResult.model_validate_json(result.stdout)


def probe_audio_rates(path: pathlib.Path) -> list[int]:
    """The sample rate of each audio stream, in order."""
    return [stream.sample_rate for stream in run_ffprobe(path, "-select_streams", "a", "-show_entries", "stream=sample_rate").streams]


def probe(path: pathlib.Path) -> VideoInfo:
    """Raises ValueError (a pydantic.ValidationError, for missing entries) if the file has no usable video stream."""
    result = run_ffprobe(path, "-show_entries", "stream=codec_type,codec_name,width,height,avg_frame_rate:format=duration")
    video = next((stream for stream in result.streams if stream.codec_type == "video"), None)
    if video is None:
        raise ValueError(f"{path.name} has no video stream")
    return VideoInfo(
        duration = result.format.duration,
        width = video.width,
        height = video.height,
        fps = video.fps,
        video_codec = video.codec_name,
        audio_tracks = sum(stream.codec_type == "audio" for stream in result.streams),
    )


def make_mixed_copy(source: pathlib.Path, dest: pathlib.Path, audio_tracks: int) -> None:
    """A copy of `source` for playing in the browser, which only plays a file's first audio track: the same video stream,
          with every audio track mixed into one (see MIC_MIX)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(dest.stem + ".partial" + dest.suffix)
    try:
        subprocess.run(
            [FFMPEG, "-v", "error", "-y", "-i", str(source), "-filter_complex", track_inputs(0, list(range(audio_tracks))).rstrip(",") + "[a]",
             "-map", "0:v:0", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", str(temp)],
            check=True, capture_output=True, creationflags=NO_WINDOW,
        )
        replace_with_retry(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


def make_thumbnail(source: pathlib.Path, dest: pathlib.Path, at_seconds: float, width: int = 480) -> None:
    """Save the frame at `at_seconds` as a JPEG, scaled to `width`."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-ss", f"{at_seconds:.3f}", "-i", str(source),
         "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", str(dest)],
        check=True, creationflags=NO_WINDOW,
    )


####################################################################################################
# Preset -> ffmpeg translation

VIDEO_ENCODERS = {
    "nvenc_h265": "hevc_nvenc",
    "nvenc_h264": "h264_nvenc",
    "nvenc_av1": "av1_nvenc",
    "x264": "libx264",
    "x265": "libx265",
    "svt_av1": "libsvtav1",
}
NVENC_PRESETS = {"fastest": "p1", "faster": "p2", "fast": "p3", "medium": "p4", "slow": "p5", "slower": "p6", "slowest": "p7"}
NVENC_OPTIONS = {"bframes": "-bf", "rc-lookahead": "-rc-lookahead", "ref": "-refs"}
AUDIO_ENCODERS = {"av_aac": "aac", "ca_aac": "aac", "opus": "libopus", "ac3": "ac3", "eac3": "eac3", "flac24": "flac", "mp3": "libmp3lame"}
MIXDOWN_CHANNELS = {"mono": 1, "stereo": 2, "dpl1": 2, "dpl2": 2, "5point1": 6}

# Clips recorded with the mic on its own track (game audio first, then the mic, same start & length):
#   encodes of the first track mix every track in at full level, limited so the sum can't clip (the mic is often as loud as the game)
MIC_MIX = "amix=inputs={count}:duration=first:normalize=0,alimiter=limit=0.97:level=0:latency=1"


@functools.cache
def nvenc_max_bframes(encoder: str) -> int:
    """NVENC rejects B-frame counts the GPU can't do (HandBrake silently clamps them), so find the limit by trial."""
    for bframes in range(8, 0, -1):
        result = subprocess.run(
            [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360", "-t", "0.1",
             "-c:v", encoder, "-bf", str(bframes), "-f", "null", "-"],
            capture_output=True, creationflags=NO_WINDOW,
        )
        if result.returncode == 0:
            logger.info("%s supports up to %d B-frames", encoder, bframes)
            return bframes
    return 0


@functools.cache
def nvenc_works(encoder: str, gpu: int) -> bool:
    """Whether CUDA device `gpu` can encode with `encoder` (e.g. RTX 30-series cards have no AV1 encoder)."""
    result = subprocess.run(
        [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360", "-t", "0.1", "-c:v", encoder, "-gpu", str(gpu), "-f", "null", "-"],
        capture_output=True, creationflags=NO_WINDOW,
    )
    return result.returncode == 0


def gpu_for(preset: Preset, gpu: int | None) -> int | None:
    """`gpu`, or another GPU when it can't do the preset's NVENC encoder (sharing that GPU's engines is still faster than the CPU).
        None (the default GPU) is left alone."""
    encoder = preset.profile.ffmpeg_encoder
    if gpu is None or not encoder.endswith("_nvenc") or nvenc_works(encoder, gpu):
        return gpu
    other = next((g for g in range(4) if g != gpu and nvenc_works(encoder, g)), None)
    logger.info("GPU %d can't encode %s: using GPU %s instead", gpu, encoder, other)
    return other


def even(value: float) -> int:
    """`value` rounded to the nearest even number, at least 2 (4:2:0 video needs even sizes)."""
    return max(2, int(round(value / 2)) * 2)


def video_filters(profile: VidCoderProfile, info: VideoInfo, zoom: float = 1.0) -> list[str]:
    """`zoom` > 1 magnifies the middle of the preset's frame, keeping its output size (for slow-mo replays)."""
    filters = []
    width, height = info.width, info.height
    left = top = 0

    crop = profile.crop
    if any((crop.top, crop.bottom, crop.left, crop.right)):
        width -= crop.left + crop.right
        height -= crop.top + crop.bottom
        if width <= 0 or height <= 0:
            raise ValueError(f"Preset crops more than the whole {info.width}x{info.height} frame")
        left, top = crop.left, crop.top
    elif profile.cropping_type == "Automatic":
        logger.warning("Automatic cropping isn't supported, encoding uncropped")

    max_w, max_h = profile.width, profile.height
    if profile.sizing_mode == "Manual" and max_w and max_h:
        out_w, out_h = max_w, max_h
    else:
        scale = min(max_w / width if max_w else 1.0, max_h / height if max_h else 1.0)
        if profile.scaling_mode == "DownscaleOnly":
            scale = min(scale, 1.0)
        out_w, out_h = width * scale, height * scale
    out_w, out_h = even(out_w), even(out_h)
    if zoom > 1:  # Crop the middle out of the source (rather than the scaled frame) so it keeps every pixel it can
        zoomed_w, zoomed_h = even(width / zoom), even(height / zoom)
        left += (width - zoomed_w) // 4 * 2  # Even offsets, for 4:2:0 chroma
        top += (height - zoomed_h) // 4 * 2
        width, height = zoomed_w, zoomed_h
    if (left, top, width, height) != (0, 0, info.width, info.height):
        filters.append(f"crop={width}:{height}:{left}:{top}")
    if (out_w, out_h) != (width, height):
        filters.append(f"scale={out_w}:{out_h}:flags=lanczos")
    filters.append("setsar=1")

    if profile.framerate:
        filters.append(f"fps={profile.framerate:g}")
    return filters


def audio_args(profile: VidCoderProfile, sources: list[str] | None = None) -> tuple[list[str], int]:
    """ffmpeg audio args, plus the total audio bitrate in kbps (needed to hit a target size).
        `sources` are filtergraph outputs to use instead of the input's tracks, one per encoding (for slow-mo): those can't be copied,
          and their gain is applied in the graph."""
    args: list[str] = []
    total_kbps = 0
    for index, encoding in enumerate(profile.audio_encodings):
        if sources is not None and index >= len(sources):
            break  # The source has fewer audio tracks than the preset encodes
        args += ["-map", sources[index] if sources is not None else f"0:a:{encoding.track}?"]
        if encoding.encoder.startswith("copy") and sources is None:
            args += [f"-c:a:{index}", "copy"]
            continue
        args += [f"-c:a:{index}", AUDIO_ENCODERS.get(encoding.encoder, "aac")]
        if encoding.bitrate:
            args += [f"-b:a:{index}", f"{encoding.bitrate}k"]
            total_kbps += encoding.bitrate
        if channels := MIXDOWN_CHANNELS.get(encoding.mixdown):
            args += [f"-ac:a:{index}", str(channels)]
        if encoding.sample_rate_raw:
            args += [f"-ar:a:{index}", str(encoding.sample_rate_raw)]
        if encoding.gain and sources is None:
            args += [f"-filter:a:{index}", f"volume={encoding.gain:g}dB"]
    return args, total_kbps


def length_adjusted_target(target_mb: float, duration: float) -> float:
    """The size to aim for: lower for short clips, which NVENC overshoots, higher for longer ones (see TARGET_OFFSETS_MB)."""
    return target_mb + next(offset for seconds, offset in TARGET_OFFSETS_MB if duration < seconds)


def target_video_kbps(target_mb: float, duration: float, audio_kbps: int) -> int:
    """Same idea as VidCoder: the size budget (in MiB) minus audio, spread over the duration.
        The 6% margin covers the container plus NVENC's usual overshoot, so most encodes hit the target in one pass."""
    total_kbits = target_mb * MIB * 8 / 1000 * 0.94
    return max(100, int(total_kbits / duration - audio_kbps))


def video_args(profile: VidCoderProfile, video_kbps: int | None, gpu: int | None = None) -> list[str]:
    """ffmpeg's video encoder args for the profile: a target bitrate (`video_kbps`) or else the preset's quality."""
    encoder = profile.ffmpeg_encoder
    args = ["-c:v", encoder]
    is_nvenc = encoder.endswith("_nvenc")
    if is_nvenc and gpu is not None:
        args += ["-gpu", str(gpu)]

    if preset := profile.video_preset:
        args += ["-preset", NVENC_PRESETS.get(preset, preset) if is_nvenc else preset]
    if is_nvenc:
        args += ["-tune", "hq", "-spatial-aq", "1", "-temporal-aq", "1"]

    for option in filter(None, profile.video_options.split(":")):
        key, _, value = option.partition("=")
        if is_nvenc and key in NVENC_OPTIONS:
            if key == "bframes":
                value = str(min(int(value), nvenc_max_bframes(encoder)))
            args += [NVENC_OPTIONS[key], value]
        elif not is_nvenc and encoder in ("libx264", "libx265"):
            args += [f"-{'x264' if encoder == 'libx264' else 'x265'}-params", option]
        else:
            logger.warning("Ignoring unsupported video option %r for %s", option, encoder)

    if video_kbps is not None:
        args += ["-b:v", f"{video_kbps}k"]
        if is_nvenc:
            args += ["-rc", "vbr", "-multipass", "fullres", "-maxrate", f"{video_kbps * 2}k", "-bufsize", f"{video_kbps * 2}k"]
    else:
        quality = f"{profile.quality:g}"
        args += ["-rc", "vbr", "-cq", quality, "-b:v", "0"] if is_nvenc else ["-crf", quality]

    if encoder == "hevc_nvenc":
        args += ["-tag:v", "hvc1"]  # Lets browsers / Discord / Apple players recognise HEVC in MP4
    return args


def encoding_tracks(profile: VidCoderProfile, track_count: int) -> list[tuple[list[int], float]]:
    """For each audio encoding the source has a track for: the source tracks it uses
          (every one, mixed, for an encoding of the first track: see MIC_MIX) and its gain."""
    tracks = []
    for encoding in profile.audio_encodings:
        if encoding.track >= track_count:
            break
        tracks.append((list(range(track_count)) if encoding.track == 0 else [encoding.track], encoding.gain))
    return tracks


def track_inputs(input_index: int, tracks: list[int]) -> str:
    """Filtergraph inputs for the input's `tracks`, mixed into one when there are several, ready for more filters."""
    labels = "".join(f"[{input_index}:a:{track}]" for track in tracks)
    return f"{labels}{MIC_MIX.format(count=len(tracks))}," if len(tracks) > 1 else labels


def mixed_audio_graph(profile: VidCoderProfile, track_count: int) -> tuple[str, list[str]] | None:
    """Without slow-mo: a filtergraph mixing the mic in, plus its audio outputs, or None when there's nothing to mix."""
    tracks = encoding_tracks(profile, track_count)
    if all(len(sources) == 1 for sources, _ in tracks):
        return None
    graph = [f"{track_inputs(0, sources)}{f'volume={gain:g}dB' if gain else 'anull'}[a{index}]" for index, (sources, gain) in enumerate(tracks)]
    return ";".join(graph), [f"[a{index}]" for index in range(len(tracks))]


def slowmo_graph(profile: VidCoderProfile, info: VideoInfo, slowmo: SlowMo, audio_rates: list[int]) -> tuple[str, list[str]]:
    """A filtergraph joining input 0 (the main range) & input 1 (the slow-mo range, slowed down), plus its audio outputs,
          one per audio encoding.
        Slowed video repeats frames to keep the frame rate; slowed audio plays at a lower sample rate,
          so it pitches down like slowed tape."""
    filters, slow_filters = video_filters(profile, info), video_filters(profile, info, slowmo.zoom)
    if not any(f.startswith("fps=") for f in filters):
        filters.append(f"fps={info.fps:.6f}")
        slow_filters.append(f"fps={info.fps:.6f}")
    tracks = encoding_tracks(profile, len(audio_rates))

    graph = [
        f"[0:v:0]setpts=PTS-STARTPTS,{','.join(filters)}[v0]",
        f"[1:v:0]setpts=(PTS-STARTPTS)/{slowmo.speed:g},{','.join(slow_filters)}[v1]",
    ]
    for index, (sources, _) in enumerate(tracks):
        rate = audio_rates[sources[0]]
        graph.append(f"{track_inputs(0, sources)}asetpts=PTS-STARTPTS[a0_{index}]")
        graph.append(f"{track_inputs(1, sources)}asetpts=PTS-STARTPTS,asetrate={round(rate * slowmo.speed)},aresample={rate}[a1_{index}]")
    segments = "".join(f"[v{n}]" + "".join(f"[a{n}_{index}]" for index in range(len(tracks))) for n in (0, 1))
    outputs = "".join(f"[ac{index}]" for index in range(len(tracks)))
    graph.append(f"{segments}concat=n=2:v=1:a={len(tracks)}[v]{outputs}")
    for index, (_, gain) in enumerate(tracks):
        graph.append(f"[ac{index}]volume={gain:g}dB[a{index}]" if gain else f"[ac{index}]anull[a{index}]")
    return ";".join(graph), [f"[a{index}]" for index in range(len(tracks))]


def build_command(
    source: pathlib.Path, dest: pathlib.Path, preset: Preset, info: VideoInfo, start: float, end: float, video_kbps: int | None,
    gpu: int | None = None, slowmo: SlowMo | None = None, audio_rates: list[int] | None = None,
) -> list[str]:
    """`gpu` is the CUDA device index used for decoding & NVENC (None = the default GPU).
        With `slowmo`, that range is appended slowed down (`audio_rates`: the source's, from probe_audio_rates)."""
    profile = preset.profile
    hwaccel = ["-hwaccel", "cuda", *(["-hwaccel_device", str(gpu)] if gpu is not None else [])]
    if slowmo:
        graph, audio_sources = slowmo_graph(profile, info, slowmo, audio_rates or [])
        audio, _ = audio_args(profile, audio_sources)
        slowmo_input = [*hwaccel, "-ss", f"{slowmo.start:.3f}", "-to", f"{slowmo.end:.3f}", "-i", str(source)]
        video = ["-filter_complex", graph, "-map", "[v]"]
    else:
        slowmo_input = []
        video = ["-map", "0:v:0", "-vf", ",".join(video_filters(profile, info))]
        if mixed := mixed_audio_graph(profile, info.audio_tracks):
            graph, audio_sources = mixed
            audio, _ = audio_args(profile, audio_sources)
            video = ["-filter_complex", graph, *video]
        else:
            audio, _ = audio_args(profile)
    return [
        FFMPEG, "-hide_banner", "-v", "error", "-y",
        *hwaccel, "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(source),
        *slowmo_input,
        *video,
        *video_args(profile, video_kbps, gpu),
        "-fps_mode", "passthrough",
        *audio,
        "-map_metadata", "-1",
        *(["-movflags", "+faststart"] if dest.suffix == ".mp4" else []),
        str(dest),
    ]


####################################################################################################
# Encoding


def run_ffmpeg(command: list[str], duration: float, fps: float, progress: typing.Callable[[float], None] | None) -> None:
    """Run ffmpeg, reporting progress (0-1) from its `-progress` output.
        Uses the encoded frame count, since `out_time` only advances in whole-second steps (the MP4 muxer buffers),
          falling back to it if the frame rate is unknown."""
    command = [*command[:-1], "-progress", "pipe:1", "-stats_period", "0.1", "-nostats", command[-1]]
    with tempfile.TemporaryFile() as stderr:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=stderr, text=True, creationflags=NO_WINDOW)
        assert process.stdout is not None
        for line in process.stdout:
            key, _, value = line.strip().partition("=")
            if not progress or not value.isdigit():
                continue
            if key == "frame" and fps > 0:
                progress(min(int(value) / (duration * fps), 1.0))
            elif key == "out_time_us" and fps <= 0:
                progress(min(int(value) / 1e6 / duration, 1.0))
        if process.wait() != 0:
            stderr.seek(0)
            raise RuntimeError(f"ffmpeg failed: {stderr.read().decode(errors='replace').strip()[-2000:]}")


def encode(
    source: pathlib.Path, dest: pathlib.Path, preset: Preset, start: float = 0.0, end: float | None = None,
    progress: typing.Callable[[float, int], None] | None = None, gpu: int | None = None, slowmo: SlowMo | None = None,
) -> pathlib.Path:
    """Encode `source[start:end]` (then `slowmo`'s range slowed down, if given) to `dest` with a VidCoder preset.
        Target-size encodes that land at or over SIZE_LIMIT_MB are redone at a lower bitrate.
        Writes to a temp file first so a half-written encode never looks finished.
        `progress` is called with (fraction of the current pass, pass number)."""
    info = probe(source)
    end = info.duration if end is None else min(end, info.duration)
    duration = end - start
    if duration <= 0.05:
        raise ValueError(f"Empty range {start:.2f}-{end:.2f}")
    audio_rates = None
    if slowmo:
        slowmo = slowmo.model_copy(update={"end": min(slowmo.end, info.duration)})
        if slowmo.end - slowmo.start <= 0.05:
            raise ValueError(f"Empty slow-mo range {slowmo.start:.2f}-{slowmo.end:.2f}")
        duration += slowmo.duration
        audio_rates = probe_audio_rates(source)

    temp = dest.with_name(dest.stem + ".partial" + dest.suffix)

    target_mb = preset.target_size_mb and length_adjusted_target(preset.target_size_mb, duration)
    _, audio_kbps = audio_args(preset.profile)
    video_kbps = target_video_kbps(target_mb, duration, audio_kbps) if target_mb else None

    attempts: list[SizeAttempt] = []
    for attempt in range(1, MAX_SIZE_ATTEMPTS + 1):
        dest.parent.mkdir(parents=True, exist_ok=True)  # Each attempt, in case the folder was deleted or renamed since
        command = build_command(source, temp, preset, info, start, end, video_kbps, gpu, slowmo, audio_rates)
        logger.info("Encoding %s [%.2f-%.2f]%s with %r%s%s", source.name, start, end,
                    f" + slow-mo [{slowmo.start:.2f}-{slowmo.end:.2f}] at {slowmo.speed:g}x, {slowmo.zoom:.0%} zoom" if slowmo else "", preset.name,
                    f" at {video_kbps} kbps" if video_kbps else "", f" on GPU {gpu}" if gpu is not None else "")
        try:
            run_ffmpeg(command, duration, info.fps, progress and functools.partial(lambda attempt, fraction: progress(fraction, attempt), attempt))
        except Exception:
            temp.unlink(missing_ok=True)
            raise

        size_mb = temp.stat().st_size / MIB
        if not target_mb or video_kbps is None:
            break
        attempts.append(SizeAttempt(aimed_mb=round(target_mb, 3), kbps=video_kbps, mb=round(size_mb, 3)))
        if size_mb < SIZE_LIMIT_MB:
            break
        if attempt == MAX_SIZE_ATTEMPTS:
            temp.unlink(missing_ok=True)
            log_sizes(dest, preset, duration, attempts)
            raise RuntimeError(f"Still {size_mb:.2f} MiB after {attempt} attempts, over the {SIZE_LIMIT_MB:g} MiB limit")
        overshoot = size_mb / target_mb
        target_mb -= RETRY_STEP_MB
        while target_mb * overshoot >= SIZE_LIMIT_MB * 0.985 and target_mb > RETRY_STEP_MB:  # Leave a little room for wobble
            target_mb -= RETRY_STEP_MB
        logger.info("Got %.2f MiB, over the %g MiB limit: retrying aiming at %.2f MiB", size_mb, SIZE_LIMIT_MB, target_mb)
        video_kbps = target_video_kbps(target_mb, duration, audio_kbps)

    if attempts:
        log_sizes(dest, preset, duration, attempts)
    replace_with_retry(temp, dest)
    logger.info("Wrote %s (%.2f MiB)", dest.name, dest.stat().st_size / MIB)
    return dest


class SizeAttempt(pydantic.BaseModel):
    """One pass of a target-size encode."""
    aimed_mb: float  # The size it aimed for (see TARGET_OFFSETS_MB & RETRY_STEP_MB)
    kbps: int        # The video bitrate that came to
    mb: float        # The size it came out at


class SizeLogEntry(pydantic.BaseModel):
    """A line of SIZE_LOG: one target-size encode, with every pass it took."""
    time: str
    file: str
    preset: str
    target_mb: float | None
    duration: float
    attempts: list[SizeAttempt]


def log_sizes(dest: pathlib.Path, preset: Preset, duration: float, attempts: list[SizeAttempt]) -> None:
    """Append a target-size encode's passes to SIZE_LOG."""
    entry = SizeLogEntry(
        time = time.strftime("%Y-%m-%dT%H:%M:%S"),
        file = dest.name,
        preset = preset.name,
        target_mb = preset.target_size_mb,
        duration = round(duration, 2),
        attempts = attempts,
    )
    try:
        SIZE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with SIZE_LOG.open("a", encoding="utf-8") as log:
            log.write(entry.model_dump_json() + "\n")
    except OSError:
        logger.exception("Couldn't log the encode's size to %s", SIZE_LOG.name)


def replace_with_retry(old: pathlib.Path, new: pathlib.Path, timeout: float = 15.0) -> None:
    """Windows won't move a file something has open, and a freshly written one often gets opened briefly
          (antivirus, the search indexer, Explorer's thumbnails), so keep trying for a bit."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            old.replace(new)
            return
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.25)
