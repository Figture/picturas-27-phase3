"""Video audio management adapted from PL3-G5 and PL2-G4 for the video worker.

Supports three project-wide modes:
- remove: strips audio tracks (-an), copying the video stream without re-encoding.
  Succeeds cleanly when the source video already has no audio track.
- extract: extracts the audio track to a valid .m4a file (AAC remux when the source
  audio is already AAC, AAC re-encode otherwise). Fails clearly when no audio exists.
- replace: replaces the audio track with a user-uploaded audio file synchronized to
  the video duration (trimmed or padded with silence via filter_complex).
"""
import json
import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

MODES = ("remove", "replace", "extract")
ALLOWED_AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".aac", ".ogg", ".flac"}
MIN_DISK_FREE_BYTES = 64 * 1024 * 1024
FFPROBE_TIMEOUT_S = 30


class InvalidAudio(ValueError):
    """Invalid audio operation parameters or unsupported media."""


class AudioNotFoundError(ValueError):
    """Missing audio track on extract or missing replacement audio file."""


class AudioTimeoutError(TimeoutError):
    """Audio processing exceeded its duration-proportional timeout."""


def processing_timeout(duration_seconds: float) -> float:
    """Return timeout in seconds proportional to video duration (3 * duration + 60)."""
    return 3.0 * float(duration_seconds) + 60.0


def _validate_audio_filename(filename) -> str:
    if not isinstance(filename, str) or not filename.strip():
        raise InvalidAudio("Replace mode requires an uploaded audio file")
    raw = filename.strip()
    if "/" in raw or "\\" in raw or ".." in raw or Path(raw).name != raw:
        raise InvalidAudio("Invalid audio file reference")
    ext = Path(raw).suffix.lower()
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_AUDIO_EXTENSIONS))
        raise InvalidAudio(f"Unsupported audio format '{ext or 'none'}'. Accepted: {allowed}")
    return raw


def validate_params(params) -> dict:
    """Validate audio tool parameters and return the canonical dict."""
    if not isinstance(params, dict):
        raise InvalidAudio("Audio management requires a parameters object")
    if "imgId" in params and params["imgId"] is not None:
        raise InvalidAudio("Audio management applies to all videos, not a single video")

    mode = params.get("mode")
    if not isinstance(mode, str) or mode not in MODES:
        raise InvalidAudio("Audio mode must be 'remove', 'replace', or 'extract'")

    canonical: dict = {"mode": mode}
    if mode == "replace":
        canonical["audioFile"] = _validate_audio_filename(params.get("audioFile"))
        raw_start = params.get("audioStartSeconds")
        raw_end = params.get("audioEndSeconds")
        start = 0.0
        end = None
        if raw_start is not None and raw_start != "":
            try:
                start = float(raw_start)
            except (TypeError, ValueError) as exc:
                raise InvalidAudio("audioStartSeconds must be a non-negative number") from exc
            if not math.isfinite(start) or start < 0:
                raise InvalidAudio("audioStartSeconds must be a non-negative number")
        if raw_end is not None and raw_end != "":
            try:
                end = float(raw_end)
            except (TypeError, ValueError) as exc:
                raise InvalidAudio("audioEndSeconds must be a positive number") from exc
            if not math.isfinite(end) or end <= start:
                raise InvalidAudio("audioEndSeconds must be greater than audioStartSeconds")
        canonical["audioStartSeconds"] = start
        if end is not None:
            canonical["audioEndSeconds"] = end
    return canonical


def resolve_replacement_audio(input_path: str, audio_file: str) -> Path:
    """Resolve a project-scoped replacement audio file safely without path traversal."""
    safe_name = _validate_audio_filename(audio_file)
    source = Path(input_path).resolve()

    candidates = []
    # Standard layout: <project>/src/<video> or <project>/out/<video> -> <project>/src/audio/<file>
    for parent in source.parents:
        if parent.name in {"src", "out", "preview", "tmp"}:
            candidates.append(parent.parent / "src" / "audio")
            break
    candidates.append(source.parent / "audio")

    for audio_dir in candidates:
        base = audio_dir.resolve()
        candidate = (base / safe_name).resolve()
        try:
            candidate.relative_to(base)
        except ValueError as exc:
            raise InvalidAudio("Invalid audio file reference") from exc
        if candidate.is_file():
            return candidate

    raise AudioNotFoundError(f"Replacement audio file '{safe_name}' was not found")


def probe_media(path: str) -> dict:
    """Inspect a video or audio file via ffprobe."""
    try:
        response = subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=FFPROBE_TIMEOUT_S, check=True,
        )
        data = json.loads(response.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise InvalidAudio(f"Unreadable or invalid media file: {Path(path).name}") from exc

    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration_raw = fmt.get("duration")
    if duration_raw is None and video:
        duration_raw = video.get("duration")
    if duration_raw is None and audio:
        duration_raw = audio.get("duration")
    try:
        duration = float(duration_raw or 0)
    except (TypeError, ValueError):
        duration = 0.0

    try:
        size_bytes = int(fmt.get("size") or Path(path).stat().st_size)
    except (TypeError, ValueError, OSError):
        size_bytes = 0

    return {
        "has_video": video is not None,
        "has_audio": audio is not None,
        "video_codec": (video.get("codec_name") or "").strip().lower() if video else None,
        "audio_codec": (audio.get("codec_name") or "").strip().lower() if audio else None,
        "sample_rate": int(audio["sample_rate"]) if audio and audio.get("sample_rate") else None,
        "channels": int(audio["channels"]) if audio and audio.get("channels") else None,
        "duration": duration if math.isfinite(duration) else 0.0,
        "format_name": fmt.get("format_name") or "",
        "size_bytes": size_bytes,
    }


def extract_output_path(output_path: str) -> Path:
    """Return a .m4a target path for extracted audio."""
    target = Path(output_path).resolve()
    if target.suffix.lower() != ".m4a":
        return target.with_suffix(".m4a")
    return target


def build_remove_command(source: Path, output: Path, max_duration: float | None = None) -> list[str]:
    """Build ffmpeg command that drops all audio streams while copying video."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n"]
    if max_duration is not None:
        cmd += ["-t", f"{max_duration:.3f}"]
    cmd += [
        "-i", str(source),
        "-map", "0:v:0",
        "-c", "copy",
        "-an",
        "-movflags", "+faststart",
        str(output),
    ]
    return cmd


def build_extract_command(
    source: Path,
    output: Path,
    audio_codec: str | None,
    max_duration: float | None = None,
) -> tuple[list[str], bool]:
    """Build ffmpeg command to extract audio as M4A.

    Remuxes AAC directly without re-encoding; transcodes other codecs to AAC.
    Returns (command, remuxed).
    """
    remuxed = (audio_codec or "").lower() == "aac"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n"]
    if max_duration is not None:
        cmd += ["-t", f"{max_duration:.3f}"]
    cmd += ["-i", str(source), "-map", "0:a:0", "-vn"]
    if remuxed:
        cmd += ["-c:a", "copy"]
    else:
        cmd += ["-c:a", "aac", "-b:a", "128k"]
    cmd += ["-f", "ipod", str(output)]
    return cmd, remuxed


def build_replace_command(
    source: Path,
    replacement: Path,
    output: Path,
    video_duration: float,
    start: float = 0.0,
    end: float | None = None,
) -> list[str]:
    """Build ffmpeg command to replace audio synced to the video duration."""
    atrim = f"atrim=start={float(start):.6f}"
    if end is not None:
        atrim += f":end={float(end):.6f}"
    filter_complex = f"[1:a:0]{atrim},asetpts=PTS-STARTPTS,apad[aout]"
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
        "-i", str(source),
        "-i", str(replacement),
        "-filter_complex", filter_complex,
        "-map", "0:v:0",
        "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", "128k",
        "-t", f"{float(video_duration):.3f}",
        "-movflags", "+faststart",
        str(output),
    ]


def _run_ffmpeg(cmd: list[str], timeout_s: float) -> None:
    from video_processor import ProcessingError

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioTimeoutError(
            f"Audio processing exceeded the {timeout_s:.0f}s time limit"
        ) from exc
    except OSError as exc:
        raise ProcessingError("FFmpeg could not be launched for audio processing") from exc

    if result.returncode != 0:
        detail = (result.stderr or "").strip()[-500:]
        raise ProcessingError(detail or "FFmpeg failed while processing audio")


def manage_audio(
    input_path: str,
    output_path: str,
    params: dict,
    progress_cb=None,
    preview: bool = False,
    preview_seconds: float = 3.0,
    replacement_path: str | None = None,
    timeout_override: float | None = None,
) -> dict:
    """Apply audio remove/replace/extract atomically to `input_path`."""
    from video_processor import InvalidVideo, probe

    spec = validate_params(params)
    mode = spec["mode"]

    source = Path(input_path).resolve()
    target = extract_output_path(output_path) if mode == "extract" else Path(output_path).resolve()

    if source == target or (target.exists() and source.exists() and os.path.samefile(source, target)):
        raise InvalidAudio("Input and output paths must be different")
    if not source.is_file():
        raise InvalidVideo("Source video file does not exist")

    meta = probe_media(str(source))
    if not meta["has_video"]:
        raise InvalidVideo("The file has no video stream")
    if meta["duration"] <= 0:
        raise InvalidVideo("Could not determine the video duration")

    target_duration = min(meta["duration"], float(preview_seconds)) if preview else meta["duration"]

    replacement = None
    replacement_meta = None
    if mode == "extract" and not meta["has_audio"]:
        raise AudioNotFoundError("This video has no audio track to extract")
    if mode == "replace":
        replacement = (
            Path(replacement_path).resolve()
            if replacement_path is not None
            else resolve_replacement_audio(str(source), spec["audioFile"])
        )
        if not replacement.is_file():
            raise AudioNotFoundError(f"Replacement audio file '{spec['audioFile']}' was not found")
        replacement_meta = probe_media(str(replacement))
        if not replacement_meta["has_audio"]:
            raise InvalidAudio("The uploaded replacement file has no audio stream")
        start = spec["audioStartSeconds"]
        end = spec.get("audioEndSeconds")
        if replacement_meta["duration"] > 0 and start >= replacement_meta["duration"]:
            raise InvalidAudio(
                f"Audio start ({start:.2f}s) is beyond the replacement audio duration "
                f"({replacement_meta['duration']:.2f}s)"
            )
        if end is not None and replacement_meta["duration"] > 0 and end > replacement_meta["duration"] + 1e-3:
            raise InvalidAudio(
                f"Audio end ({end:.2f}s) exceeds the replacement audio duration "
                f"({replacement_meta['duration']:.2f}s)"
            )

    target.parent.mkdir(parents=True, exist_ok=True)
    required_free = max(meta["size_bytes"] * 2, MIN_DISK_FREE_BYTES)
    if shutil.disk_usage(target.parent).free < required_free:
        raise RuntimeError("Not enough disk space to process audio")

    timeout_s = float(timeout_override) if timeout_override is not None else processing_timeout(target_duration)

    ext = ".m4a" if mode == "extract" else ".mp4"
    work = Path(tempfile.mkdtemp(prefix="audio-", dir=target.parent))
    partial = work / f"partial{ext}"

    try:
        if progress_cb:
            progress_cb(10)

        remuxed = False
        if mode == "remove":
            cmd = build_remove_command(source, partial, max_duration=target_duration if preview else None)
        elif mode == "extract":
            cmd, remuxed = build_extract_command(
                source, partial, meta["audio_codec"],
                max_duration=target_duration if preview else None,
            )
        else:
            cmd = build_replace_command(
                source, replacement, partial, target_duration,
                start=spec["audioStartSeconds"],
                end=spec.get("audioEndSeconds"),
            )

        _run_ffmpeg(cmd, timeout_s)

        if progress_cb:
            progress_cb(90)

        out_meta = probe_media(str(partial))
        if mode == "remove":
            if not out_meta["has_video"]:
                raise InvalidVideo("Audio removal produced a file without video")
            if out_meta["has_audio"]:
                raise InvalidAudio("Audio track was not removed as expected")
        elif mode == "extract":
            if not out_meta["has_audio"] or out_meta["audio_codec"] != "aac":
                raise InvalidAudio("Audio extraction did not produce a valid AAC (.m4a) file")
            if out_meta["size_bytes"] <= 0:
                raise InvalidAudio("Audio extraction produced an empty file")
        else:
            if not out_meta["has_video"] or not out_meta["has_audio"]:
                raise InvalidAudio("Audio replacement did not produce a valid video with audio")
            if out_meta["audio_codec"] != "aac":
                raise InvalidAudio("Audio replacement did not produce an AAC audio track")

        os.replace(partial, target)

        if progress_cb:
            progress_cb(100)

        if mode == "extract":
            return {
                "output_type": "audio",
                "output_path": str(target),
                "frames": 0,
                "duration": out_meta["duration"],
                "audio_codec": out_meta["audio_codec"],
                "sample_rate": out_meta["sample_rate"],
                "channels": out_meta["channels"],
                "format_name": "m4a",
                "size_bytes": out_meta["size_bytes"],
                "has_audio": True,
                "audio": {
                    "mode": "extract",
                    "remuxed": remuxed,
                    "source_codec": meta["audio_codec"],
                },
            }

        final_info = probe(str(target))
        final_info["frames"] = max(1, round(final_info["duration"] * final_info["fps"]))
        final_info["audio"] = {
            "mode": mode,
            "had_audio": meta["has_audio"],
            "audio_file": spec.get("audioFile"),
        }
        return final_info
    finally:
        shutil.rmtree(work, ignore_errors=True)
