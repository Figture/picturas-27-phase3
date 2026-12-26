"""Video text overlay (UC-F3-03) adapted from PL3-G7 for the video worker.

Supports two project-wide modes:
- hardcode: burns one or more UTF-8 text blocks into the video frames using
  ASS/libass (ffmpeg -vf ass=...), with color, resolution-scaled size, position,
  font, bold and temporal interval (start/end).
- softsub: embeds the text blocks as a selectable mov_text subtitle track inside
  the MP4 container using SRT, keeping the original audio stream (-c:a copy).
"""
import json
import math
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

MODES = ("hardcode", "softsub")
FONTS = frozenset({
    "DejaVu Sans",
    "Noto Sans",
    "Noto Serif",
    "Liberation Sans",
    "Liberation Serif",
})
DEFAULT_FONT = "DejaVu Sans"
DEFAULT_COLOR = "#FFFFFF"
DEFAULT_SIZE = 0.06
DEFAULT_X = 0.5
DEFAULT_Y = 0.85
MIN_SIZE = 0.01
MAX_SIZE = 0.5
MIN_DISK_FREE_BYTES = 64 * 1024 * 1024
FFPROBE_TIMEOUT_S = 30
HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
MP4_COPY_VIDEO_CODECS = frozenset({"h264", "hevc", "mpeg4", "av1"})


class InvalidVideoText(ValueError):
    """Invalid video text overlay parameters or text blocks."""


class VideoTextFontError(RuntimeError):
    """libass could not find any fallback font with a required glyph."""


class VideoTextCapacityError(RuntimeError):
    """Insufficient disk space to apply text overlay."""


class VideoTextTimeoutError(TimeoutError):
    """Text overlay processing exceeded its duration-proportional timeout."""


def processing_timeout(duration_seconds: float) -> float:
    """Return timeout in seconds proportional to video duration (3 * duration + 60)."""
    return 3.0 * float(duration_seconds) + 60.0


def _validate_utf8_text(value, index: int) -> str:
    if not isinstance(value, str):
        raise InvalidVideoText(f"Text block #{index + 1} must have a text string")
    if "\x00" in value:
        raise InvalidVideoText(f"Text block #{index + 1} contains invalid null bytes")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise InvalidVideoText(f"Text block #{index + 1} contains invalid UTF-8 characters") from exc
    if not value.strip():
        raise InvalidVideoText(f"Text block #{index + 1} cannot be empty")
    return value


def _validate_finite_float(value, field: str, index: int, lo: float, hi: float | None = None) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise InvalidVideoText(f"Text block #{index + 1} field '{field}' must be numeric") from exc
    if not math.isfinite(num):
        raise InvalidVideoText(f"Text block #{index + 1} field '{field}' must be finite")
    if num < lo or (hi is not None and num > hi):
        bounds = f"[{lo}, {hi}]" if hi is not None else f">= {lo}"
        raise InvalidVideoText(f"Text block #{index + 1} field '{field}' must be in {bounds}")
    return num


def validate_params(params, duration: float | None = None) -> dict:
    """Validate video_text parameters and return a canonical dict."""
    if not isinstance(params, dict):
        raise InvalidVideoText("Text overlay requires a parameters object")
    if "imgId" in params and params["imgId"] is not None:
        raise InvalidVideoText("Text overlay applies to all videos, not a single video")

    mode = params.get("mode", "hardcode")
    if not isinstance(mode, str) or mode not in MODES:
        raise InvalidVideoText("Text overlay mode must be 'hardcode' or 'softsub'")

    raw_blocks = params.get("blocks")
    if not isinstance(raw_blocks, list) or len(raw_blocks) == 0:
        raise InvalidVideoText("Text overlay requires at least one text block")

    blocks = []
    for idx, block in enumerate(raw_blocks):
        if not isinstance(block, dict):
            raise InvalidVideoText(f"Text block #{idx + 1} must be an object")
        text = _validate_utf8_text(block.get("text"), idx)
        start = _validate_finite_float(block.get("start"), "start", idx, 0.0)
        end = _validate_finite_float(block.get("end"), "end", idx, 0.0)
        if end <= start:
            raise InvalidVideoText(f"Text block #{idx + 1} end must be greater than start")
        if duration is not None and end > float(duration) + 1e-3:
            raise InvalidVideoText(
                f"Text block #{idx + 1} interval [{start:.2f}, {end:.2f}] s exceeds video duration ({duration:.2f} s)"
            )

        color = block.get("color", DEFAULT_COLOR)
        if color is None or color == "":
            color = DEFAULT_COLOR
        if not isinstance(color, str) or not HEX_COLOR_RE.match(color):
            raise InvalidVideoText(f"Text block #{idx + 1} color must be a #RRGGBB hex string")

        size = _validate_finite_float(
            DEFAULT_SIZE if block.get("size") is None else block.get("size"),
            "size", idx, MIN_SIZE, MAX_SIZE,
        )
        x = _validate_finite_float(
            DEFAULT_X if block.get("x") is None else block.get("x"),
            "x", idx, 0.0, 1.0,
        )
        y = _validate_finite_float(
            DEFAULT_Y if block.get("y") is None else block.get("y"),
            "y", idx, 0.0, 1.0,
        )

        font = block.get("font", DEFAULT_FONT)
        if font is None or font == "":
            font = DEFAULT_FONT
        if not isinstance(font, str) or font not in FONTS:
            allowed = ", ".join(sorted(FONTS))
            raise InvalidVideoText(f"Text block #{idx + 1} font must be one of: {allowed}")

        bold = bool(block.get("bold", False))
        blocks.append({
            "text": text,
            "start": start,
            "end": end,
            "color": color.upper(),
            "size": size,
            "x": x,
            "y": y,
            "font": font,
            "bold": bold,
        })

    return {"mode": mode, "blocks": blocks}


def ass_time(t: float) -> str:
    """Format seconds as ASS timestamp H:MM:SS.cc."""
    cs = int(round(max(0.0, float(t)) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def srt_time(t: float) -> str:
    """Format seconds as SRT timestamp HH:MM:SS,mmm."""
    ms = int(round(max(0.0, float(t)) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def ass_color(hex_color: str | None) -> str:
    """Convert #RRGGBB hex color into ASS &H00BBGGRR& format."""
    c = (hex_color or DEFAULT_COLOR).lstrip("#")
    if len(c) != 6:
        c = "FFFFFF"
    r, g, b = c[0:2], c[2:4], c[4:6]
    return f"&H00{b}{g}{r}&".upper()


def ass_escape(text: str) -> str:
    """Escape special ASS override characters while preserving newlines as \\N."""
    return (
        str(text)
        .replace("\\", "⧵")
        .replace("{", "(")
        .replace("}", ")")
        .replace("\r", "")
        .replace("\n", "\\N")
    )


def build_ass(blocks: list[dict], width: int, height: int) -> str:
    """Build a complete UTF-8 ASS script for hardcoding text blocks."""
    lines = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {int(width)}",
        f"PlayResY: {int(height)}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{DEFAULT_FONT},48,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
        "0,0,0,0,100,100,0,0,1,2,0,5,10,10,10,1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for b in blocks:
        font = b.get("font") if b.get("font") in FONTS else DEFAULT_FONT
        size = max(8, int(round(float(b.get("size", DEFAULT_SIZE)) * height)))
        x = int(round(float(b.get("x", DEFAULT_X)) * width))
        y = int(round(float(b.get("y", DEFAULT_Y)) * height))
        tags = (
            f"{{\\an5\\pos({x},{y})\\fn{font}\\fs{size}\\c{ass_color(b.get('color'))}"
            + ("\\b1" if b.get("bold") else "")
            + "}"
        )
        lines.append(
            f"Dialogue: 0,{ass_time(b['start'])},{ass_time(b['end'])},Default,,0,0,0,,{tags}{ass_escape(b['text'])}"
        )
    return "\n".join(lines) + "\n"


def build_srt(blocks: list[dict]) -> str:
    """Build a UTF-8 SRT file with blocks sorted chronologically by start time."""
    out = []
    for i, b in enumerate(sorted(blocks, key=lambda x: x["start"]), start=1):
        out += [
            str(i),
            f"{srt_time(b['start'])} --> {srt_time(b['end'])}",
            str(b["text"]).replace("\r", ""),
            "",
        ]
    return "\n".join(out)


def _escape_filter_path(path: Path) -> str:
    """Escape a filesystem path for FFmpeg's filtergraph argument parser."""
    s = str(path)
    s = s.replace("\\", "\\\\")
    s = s.replace(":", "\\:")
    s = s.replace("'", "\\'")
    s = s.replace(",", "\\,")
    s = s.replace("[", "\\[")
    s = s.replace("]", "\\]")
    return s


def probe_media(path: str) -> dict:
    """Probe a video file with ffprobe, including subtitle stream count."""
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
    subtitle_streams = sum(1 for s in streams if s.get("codec_type") == "subtitle")
    if video is None:
        raise InvalidVideo("The file has no video stream")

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
        "video_codec": (video.get("codec_name") or "").strip().lower(),
        "audio_codec": (audio.get("codec_name") or "").strip().lower() if audio else None,
        "has_audio": audio is not None,
        "subtitle_streams": subtitle_streams,
        "format_name": fmt.get("format_name") or "",
        "size_bytes": size_bytes,
    }


def _build_hardcode_command(
    source: Path,
    ass_path: Path,
    output: Path,
    max_duration: float | None = None,
) -> list[str]:
    vf = f"pad=ceil(iw/2)*2:ceil(ih/2)*2,ass={_escape_filter_path(ass_path)}"
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "verbose", "-nostdin", "-n",
        "-i", str(source),
    ]
    if max_duration is not None:
        cmd += ["-t", f"{max_duration:.3f}"]
    cmd += [
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        "-progress", "pipe:1", "-nostats",
        str(output),
    ]
    return cmd


def _build_softsub_command(
    source: Path,
    srt_path: Path,
    output: Path,
    video_codec: str,
    max_duration: float | None = None,
) -> list[str]:
    can_copy_video = video_codec in MP4_COPY_VIDEO_CODECS
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
        "-i", str(source),
        "-i", str(srt_path),
    ]
    if max_duration is not None:
        cmd += ["-t", f"{max_duration:.3f}"]
    cmd += ["-map", "0:v:0", "-map", "0:a:0?", "-map", "1:0"]
    if can_copy_video:
        cmd += ["-c:v", "copy"]
    else:
        cmd += [
            "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p",
        ]
    cmd += [
        "-c:a", "copy",
        "-c:s", "mov_text",
        "-metadata:s:s:0", "language=por",
        "-movflags", "+faststart",
        "-progress", "pipe:1", "-nostats",
        str(output),
    ]
    return cmd


def _run_ffmpeg_with_progress(
    cmd: list[str],
    target_duration: float,
    timeout_s: float,
    progress_cb=None,
) -> str:
    """Run ffmpeg with duration-proportional timeout and return stderr text."""
    from video_processor import ProcessingError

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
        with tempfile.TemporaryFile() as err_file:
            started = time.monotonic()
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err_file)
            except OSError as exc:
                raise ProcessingError("FFmpeg could not be launched for text overlay") from exc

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
                    raise VideoTextTimeoutError(
                        f"Video text overlay exceeded the {timeout_s:.0f}s time limit"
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
                raise VideoTextTimeoutError(
                    f"Video text overlay exceeded the {timeout_s:.0f}s time limit"
                )
            reader.join(timeout=2)

            err_file.seek(0)
            full_log = err_file.read().decode("utf-8", errors="replace")
            if proc.returncode != 0:
                detail = full_log.strip()[-500:]
                raise ProcessingError(detail or "FFmpeg could not apply text overlay")
            return full_log
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if reader is not None:
                reader.join(timeout=2)
            if proc.stdout is not None:
                proc.stdout.close()


def _detect_font_issues(log: str) -> list[str]:
    """Inspect libass verbose output for missing glyphs or fallback fonts."""
    if "failed to find any fallback with glyph" in log:
        raise VideoTextFontError(
            "Some text characters cannot be rendered by any available font"
        )
    warnings = []
    if "fontselect: (" in log:
        selected = [line for line in log.splitlines() if "fontselect: (" in line]
        for line in selected:
            resolved = line.split("->", 1)[1] if "->" in line else line
            if "Noto" not in resolved and "DejaVu" not in resolved and "Liberation" not in resolved:
                warnings.append("font_fallback_used")
                break
    return warnings


def apply_text_overlay(
    input_path: str,
    output_path: str,
    params: dict,
    progress_cb=None,
    preview: bool = False,
    preview_seconds: float = 3.0,
    timeout_override: float | None = None,
) -> dict:
    """Apply hardcode or softsub text overlay atomically to `input_path`.

    Never modifies `input_path` and never leaves a partial file at `output_path`.
    """
    from video_processor import InvalidVideo, probe

    # Validate structure first before probing media.
    validate_params(params)

    source = Path(input_path).resolve()
    target = Path(output_path).resolve()
    if source == target or (target.exists() and source.exists() and os.path.samefile(source, target)):
        raise InvalidVideoText("Input and output paths must be different")
    if not source.is_file():
        raise InvalidVideo("Source video file does not exist")

    meta = probe_media(str(source))
    # Validate block intervals against full source duration even in preview mode.
    spec = validate_params(params, duration=meta["duration"])
    mode = spec["mode"]
    blocks = spec["blocks"]

    target_duration = min(meta["duration"], float(preview_seconds)) if preview else meta["duration"]

    target.parent.mkdir(parents=True, exist_ok=True)
    required_free = max(meta["size_bytes"] * 2, MIN_DISK_FREE_BYTES)
    if shutil.disk_usage(target.parent).free < required_free:
        raise VideoTextCapacityError("Not enough disk space to apply text overlay")

    timeout_s = float(timeout_override) if timeout_override is not None else processing_timeout(target_duration)

    work = Path(tempfile.mkdtemp(prefix="video-text-", dir=target.parent))
    partial = work / "partial.mp4"
    warnings: list[str] = []

    try:
        if mode == "softsub":
            srt_path = work / "subs.srt"
            with open(srt_path, "w", encoding="utf-8") as fh:
                fh.write(build_srt(blocks))
            cmd = _build_softsub_command(
                source, srt_path, partial, meta["video_codec"],
                max_duration=target_duration if preview else None,
            )
            _run_ffmpeg_with_progress(cmd, target_duration, timeout_s, progress_cb)
        else:
            out_w = meta["width"] if meta["width"] % 2 == 0 else meta["width"] + 1
            out_h = meta["height"] if meta["height"] % 2 == 0 else meta["height"] + 1
            ass_path = work / "subs.ass"
            with open(ass_path, "w", encoding="utf-8") as fh:
                fh.write(build_ass(blocks, out_w, out_h))
            cmd = _build_hardcode_command(
                source, ass_path, partial,
                max_duration=target_duration if preview else None,
            )
            log = _run_ffmpeg_with_progress(cmd, target_duration, timeout_s, progress_cb)
            warnings.extend(_detect_font_issues(log))

        if progress_cb:
            progress_cb(99)

        out_meta = probe_media(str(partial))
        if meta["has_audio"] and not out_meta["has_audio"]:
            raise InvalidVideo("Audio track was lost while applying text overlay")
        if mode == "softsub" and out_meta["subtitle_streams"] < 1:
            raise InvalidVideoText("The subtitle track was not embedded in the output MP4")

        os.replace(partial, target)
        if progress_cb:
            progress_cb(100)

        final_info = probe(str(target))
        final_info["frames"] = max(1, round(final_info["duration"] * final_info["fps"]))
        final_info["subtitle_streams"] = out_meta["subtitle_streams"]
        final_info["text_overlay"] = {
            "mode": mode,
            "blocks": len(blocks),
            "language": "por" if mode == "softsub" else None,
            "warning": "; ".join(warnings) if warnings else None,
            "warnings": warnings,
        }
        return final_info
    finally:
        shutil.rmtree(work, ignore_errors=True)
