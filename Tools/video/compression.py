"""Single-pass video compression adapted from PL2-G6 for the polymorphic video worker.

Supports quality presets (high, medium, small), ffprobe input/output validation,
duration-proportional timeouts, disk capacity checks, atomic writes, and a
predictable fallback when compression does not reduce file size.
"""
import json
import math
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

PROFILES = {
    "high": {"crf": 23, "audio_bitrate": "160k", "preset": "veryfast"},
    "medium": {"crf": 28, "audio_bitrate": "128k", "preset": "veryfast"},
    "small": {
        "crf": 32,
        "audio_bitrate": "96k",
        "preset": "veryfast",
        "max_long_edge": 1280,
        "max_short_edge": 720,
    },
}

IMAGE_ONLY_CODECS = {"png", "mjpeg", "webp", "bmp", "gif", "tiff"}
IMAGE_ONLY_FORMATS = {"image2", "png_pipe", "jpeg_pipe", "webp_pipe"}
MIN_DISK_FREE_BYTES = 64 * 1024 * 1024
FFPROBE_TIMEOUT_S = 30


class InvalidCompression(ValueError):
    """Invalid compression parameters."""


class CompressionCapacityError(RuntimeError):
    """Insufficient disk space to compress the video."""


class CompressionTimeoutError(TimeoutError):
    """Compression exceeded its duration-proportional timeout."""


def validate_params(params) -> str:
    """Validate compress tool parameters and return the canonical quality name."""
    if not isinstance(params, dict):
        raise InvalidCompression("Compression requires a parameters object")
    if "imgId" in params and params["imgId"] is not None:
        raise InvalidCompression("Compression applies to all videos, not a single video")
    quality = params.get("quality", "medium")
    if not isinstance(quality, str) or quality not in PROFILES:
        raise InvalidCompression("Compression quality must be 'high', 'medium', or 'small'")
    return quality


def processing_timeout(duration_seconds: float) -> float:
    """Return timeout in seconds proportional to video duration (3 * duration + 60)."""
    return 3.0 * float(duration_seconds) + 60.0


def probe_video(path: str) -> dict:
    """Probe and validate a video file with ffprobe."""
    from video_processor import InvalidVideo

    try:
        response = subprocess.run(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=FFPROBE_TIMEOUT_S, check=True,
        )
        data = json.loads(response.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise InvalidVideo("Unreadable or invalid video file") from exc

    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        raise InvalidVideo("The file has no video stream")

    format_names = {f.strip().lower() for f in (fmt.get("format_name") or "").split(",") if f.strip()}
    video_codec = (video.get("codec_name") or "").strip().lower()
    if not video_codec or video_codec in IMAGE_ONLY_CODECS or format_names <= IMAGE_ONLY_FORMATS:
        raise InvalidVideo(f"Unsupported video format or codec '{video_codec or 'unknown'}'")

    try:
        duration = float(fmt.get("duration") or video.get("duration") or 0)
        width = int(video["width"])
        height = int(video["height"])
    except (TypeError, ValueError, KeyError) as exc:
        raise InvalidVideo("Invalid video dimensions or duration") from exc

    if not math.isfinite(duration) or duration <= 0 or width <= 0 or height <= 0:
        raise InvalidVideo("Invalid video duration or dimensions")

    try:
        size_bytes = int(fmt.get("size") or Path(path).stat().st_size)
    except (TypeError, ValueError, OSError) as exc:
        raise InvalidVideo("Unable to determine video file size") from exc

    if size_bytes <= 0:
        raise InvalidVideo("Video file is empty")

    return {
        "duration": duration,
        "width": width,
        "height": height,
        "video_codec": video_codec,
        "audio_codec": (audio.get("codec_name") or "").strip().lower() if audio else None,
        "has_audio": audio is not None,
        "format_name": fmt.get("format_name") or "",
        "major_brand": ((fmt.get("tags") or {}).get("major_brand") or "").strip().lower(),
        "size_bytes": size_bytes,
    }


def build_command(source: Path, output: Path, quality: str, max_duration: float | None = None) -> list[str]:
    """Build the single-pass ffmpeg compression command."""
    if quality not in PROFILES:
        raise InvalidCompression("Compression quality must be 'high', 'medium', or 'small'")
    profile = PROFILES[quality]

    video_filter = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
    if "max_long_edge" in profile:
        long_edge = profile["max_long_edge"]
        short_edge = profile["max_short_edge"]
        # Bound each orientation without upscaling and round down to even dimensions.
        video_filter = (
            f"scale=w='min(iw,if(gte(iw,ih),{long_edge},{short_edge}))':"
            f"h='min(ih,if(gte(iw,ih),{short_edge},{long_edge}))':"
            "force_original_aspect_ratio=decrease:force_divisible_by=2"
        )

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n"]
    if max_duration is not None:
        cmd += ["-t", f"{max_duration:.3f}"]
    cmd += [
        "-i", str(source),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", video_filter,
        "-c:v", "libx264", "-preset", profile["preset"], "-crf", str(profile["crf"]),
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", profile["audio_bitrate"],
        "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(output),
    ]
    return cmd


def _is_mp4_h264_aac(meta: dict) -> bool:
    formats = {f.strip().lower() for f in (meta.get("format_name") or "").split(",") if f.strip()}
    brand = (meta.get("major_brand") or "").strip().lower()
    mp4_brand = brand.startswith(("iso", "mp4", "avc")) or brand in {
        "dash", "m4v", "msnv", "cmfc", "cmfs", "f4v",
    }
    if "mp4" not in formats or not mp4_brand or meta.get("video_codec") != "h264":
        return False
    if meta.get("has_audio") and meta.get("audio_codec") != "aac":
        return False
    return True


def compress_video(
    input_path: str,
    output_path: str,
    params: dict | None = None,
    progress_cb=None,
    preview: bool = False,
    preview_seconds: float = 3.0,
    timeout_override: float | None = None,
) -> dict:
    """Compress `input_path` to MP4/H.264+AAC at `output_path`.

    Never modifies `input_path` and never leaves a partial file at `output_path`.
    When the re-encoded file is not smaller than the source (in full mode), keeps
    the original if it is already MP4/H.264+AAC and records a warning.
    """
    from video_processor import InvalidVideo, ProcessingError, probe

    quality = validate_params(params if params is not None else {})
    source = Path(input_path).resolve()
    target = Path(output_path).resolve()
    if source == target or (target.exists() and source.exists() and os.path.samefile(source, target)):
        raise InvalidCompression("Input and output paths must be different")

    meta = probe_video(str(source))
    target_duration = min(meta["duration"], float(preview_seconds)) if preview else meta["duration"]

    target.parent.mkdir(parents=True, exist_ok=True)
    required_free = max(meta["size_bytes"] * 2, MIN_DISK_FREE_BYTES)
    if shutil.disk_usage(target.parent).free < required_free:
        raise CompressionCapacityError("Not enough disk space to compress this video")

    timeout_s = float(timeout_override) if timeout_override is not None else processing_timeout(target_duration)

    work = Path(tempfile.mkdtemp(prefix="compress-", dir=target.parent))
    partial = work / "partial.mp4"
    proc = None
    reader = None
    lines: queue.Queue[str] = queue.Queue()
    last_pct = -1

    def report(pct: int) -> None:
        nonlocal last_pct
        if progress_cb and pct != last_pct:
            last_pct = pct
            progress_cb(pct)

    try:
        cmd = build_command(source, partial, quality, max_duration=target_duration if preview else None)
        with tempfile.TemporaryFile() as err_file:
            started = time.monotonic()
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err_file)
            except OSError as exc:
                raise ProcessingError("FFmpeg could not be launched to compress the video") from exc

            report(0)

            def read_stdout() -> None:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    lines.put(raw_line.decode("utf-8", errors="replace").strip())

            reader = threading.Thread(target=read_stdout, daemon=True)
            reader.start()

            pct = 0
            while proc.poll() is None:
                if time.monotonic() - started > timeout_s:
                    raise CompressionTimeoutError(
                        f"Video compression exceeded the {timeout_s:.0f}s time limit"
                    )
                while True:
                    try:
                        line = lines.get_nowait()
                    except queue.Empty:
                        break
                    if line.startswith("out_time_us=") and target_duration > 0:
                        try:
                            out_s = int(line.split("=", 1)[1]) / 1_000_000
                            pct = max(pct, min(98, int(out_s / target_duration * 98)))
                        except ValueError:
                            pass
                if pct > last_pct and (pct - last_pct >= 2 or pct == 98):
                    report(pct)
                time.sleep(0.05)

            if time.monotonic() - started > timeout_s:
                raise CompressionTimeoutError(
                    f"Video compression exceeded the {timeout_s:.0f}s time limit"
                )
            reader.join(timeout=2)

            if proc.returncode != 0:
                err_file.seek(0)
                detail = err_file.read()[-500:].decode("utf-8", errors="replace").strip()
                raise ProcessingError(detail or "FFmpeg could not compress this video")

        report(99)
        encoded_meta = probe_video(str(partial))
        tolerance = max(1.0, target_duration * 0.02)
        if abs(encoded_meta["duration"] - target_duration) > tolerance:
            raise InvalidVideo("Compressed video output has an invalid duration")

        compressed_size = encoded_meta["size_bytes"]
        original_size = meta["size_bytes"]
        kept_original = False
        warning = None
        final_candidate = partial

        if not preview and compressed_size >= original_size:
            if _is_mp4_h264_aac(meta):
                kept_path = work / "kept-original.mp4"
                shutil.copyfile(source, kept_path)
                final_candidate = kept_path
                kept_original = True
                warning = (
                    "Video is already well compressed; the compressed output was not smaller, "
                    "so the original file was kept."
                )
            else:
                warning = (
                    "Video was converted to MP4, but the resulting file was not smaller "
                    "than the original."
                )

        os.replace(final_candidate, target)
        report(100)

        final_info = probe(str(target))
        final_info["frames"] = max(1, round(final_info["duration"] * final_info["fps"]))
        final_size = final_info["size_bytes"]
        reduction_percent = round((1.0 - final_size / original_size) * 100.0, 2) if original_size > 0 else 0.0
        final_info["compression"] = {
            "quality": quality,
            "original_size_bytes": original_size,
            "compressed_size_bytes": compressed_size,
            "final_size_bytes": final_size,
            "kept_original": kept_original,
            "reduction_percent": reduction_percent,
            "warning": warning,
        }
        return final_info
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if reader is not None:
                reader.join(timeout=2)
            if proc.stdout is not None:
                proc.stdout.close()
        shutil.rmtree(work, ignore_errors=True)
