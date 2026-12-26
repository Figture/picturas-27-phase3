"""Tests for Tools/video/text_overlay.py (UC-F3-03) and pipeline integration."""
import shutil
import subprocess
from pathlib import Path

import pytest

import text_overlay
from text_overlay import (
    InvalidVideoText,
    VideoTextCapacityError,
    VideoTextFontError,
    VideoTextTimeoutError,
    apply_text_overlay,
    ass_color,
    ass_escape,
    ass_time,
    build_ass,
    build_srt,
    probe_media,
    processing_timeout,
    srt_time,
    validate_params,
)
from video_processor import process_video, validate_tools


def _make_video(
    path: Path,
    duration: float = 3.0,
    size: str = "320x240",
    with_audio: bool = True,
    vcodec: str = "libx264",
    acodec: str = "aac",
) -> Path:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=navy:s={size}:d={duration}:r=25",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"]
    cmd += ["-c:v", vcodec, "-pix_fmt", "yuv420p"]
    if vcodec == "libx264":
        cmd += ["-preset", "ultrafast"]
    if with_audio:
        cmd += ["-c:a", acodec]
    else:
        cmd += ["-an"]
    cmd.append(str(path))
    subprocess.run(cmd, check=True)
    return path


def _sample_blocks(text="Olá, PictuRAS! Çãõ €", start=0.2, end=2.0):
    return [{
        "text": text,
        "start": start,
        "end": end,
        "color": "#FFD700",
        "size": 0.08,
        "x": 0.5,
        "y": 0.8,
        "font": "DejaVu Sans",
        "bold": True,
    }]


class TestHelpersAndValidation:
    def test_ass_and_srt_formatting_and_escaping(self):
        assert ass_time(3661.234) == "1:01:01.23"
        assert srt_time(3661.234) == "01:01:01,234"
        assert ass_color("#FF8000") == "&H000080FF&"
        assert ass_escape("a\\b{c}d\ne") == "a⧵b(c)d\\Ne"

        ass = build_ass(_sample_blocks("Ação {1}\nLinha 2"), 640, 360)
        assert "PlayResX: 640" in ass
        assert "PlayResY: 360" in ass
        assert "\\fs29" in ass
        assert "\\pos(320,288)" in ass
        assert "\\c&H0000D7FF&" in ass
        assert "\\b1" in ass
        assert "Ação (1)\\NLinha 2" in ass

        srt = build_srt([
            {"text": "Second", "start": 2.0, "end": 3.0},
            {"text": "First — Olá!", "start": 0.0, "end": 1.5},
        ])
        assert srt.index("First — Olá!") < srt.index("Second")
        assert "00:00:00,000 --> 00:00:01,500" in srt
        assert "00:00:02,000 --> 00:00:03,000" in srt

    def test_timeout_formula(self):
        assert processing_timeout(10) == pytest.approx(90.0)
        assert processing_timeout(0) == pytest.approx(60.0)

    def test_validate_params_accepts_valid_utf8(self):
        spec = validate_params({"mode": "hardcode", "blocks": _sample_blocks()}, duration=3.0)
        assert spec["mode"] == "hardcode"
        assert spec["blocks"][0]["text"] == "Olá, PictuRAS! Çãõ €"

    @pytest.mark.parametrize("bad", [
        None,
        {"mode": "invalid", "blocks": _sample_blocks()},
        {"mode": "hardcode", "imgId": "v1", "blocks": _sample_blocks()},
        {"mode": "hardcode", "blocks": []},
        {"mode": "hardcode", "blocks": [{"text": "   ", "start": 0, "end": 1}]},
        {"mode": "hardcode", "blocks": [{"text": "bad\x00text", "start": 0, "end": 1}]},
        {"mode": "hardcode", "blocks": [{"text": "lone \ud800", "start": 0, "end": 1}]},
        {"mode": "hardcode", "blocks": [{"text": "ok", "start": -0.1, "end": 1}]},
        {"mode": "hardcode", "blocks": [{"text": "ok", "start": 2, "end": 2}]},
        {"mode": "hardcode", "blocks": [{"text": "ok", "start": 1, "end": 5}]},
        {"mode": "hardcode", "blocks": [{"text": "ok", "start": 0, "end": 1, "color": "red"}]},
        {"mode": "hardcode", "blocks": [{"text": "ok", "start": 0, "end": 1, "size": 0.9}]},
        {"mode": "hardcode", "blocks": [{"text": "ok", "start": 0, "end": 1, "x": 1.2}]},
        {"mode": "hardcode", "blocks": [{"text": "ok", "start": 0, "end": 1, "y": -0.2}]},
        {"mode": "hardcode", "blocks": [{"text": "ok", "start": 0, "end": 1, "font": "Comic Sans"}]},
    ])
    def test_validate_params_rejects_invalid_inputs(self, bad):
        with pytest.raises(InvalidVideoText):
            validate_params(bad, duration=3.0)

    def test_detect_font_issues(self):
        with pytest.raises(VideoTextFontError):
            text_overlay._detect_font_issues("[ass] failed to find any fallback with glyph 0x1234")
        warnings = text_overlay._detect_font_issues(
            "fontselect: (DejaVu Sans, 400, 0) -> /usr/share/fonts/custom/Alt.ttf"
        )
        assert warnings == ["font_fallback_used"]
        assert text_overlay._detect_font_issues(
            "fontselect: (DejaVu Sans, 400, 0) -> /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
        ) == []


class TestApplyTextOverlay:
    def test_hardcode_with_audio_preserves_audio_and_reports_metadata(self, tmp_path):
        src = _make_video(tmp_path / "src.mp4", duration=3.0, with_audio=True)
        out = tmp_path / "out.mp4"
        events = []

        info = apply_text_overlay(
            str(src), str(out),
            {"mode": "hardcode", "blocks": _sample_blocks("Olá, José! Açúcar & Café")},
            progress_cb=events.append,
        )

        assert out.is_file()
        assert info["has_audio"] is True
        assert info["width"] == 320 and info["height"] == 240
        assert info["text_overlay"]["mode"] == "hardcode"
        assert info["text_overlay"]["blocks"] == 1
        assert info["text_overlay"]["language"] is None
        assert events[0] == 0 and events[-1] == 100

    def test_hardcode_without_audio_succeeds(self, tmp_path):
        src = _make_video(tmp_path / "silent.mp4", duration=2.0, with_audio=False)
        out = tmp_path / "out.mp4"

        info = apply_text_overlay(
            str(src), str(out),
            {"mode": "hardcode", "blocks": _sample_blocks("Sem som", 0.0, 1.5)},
        )

        assert out.is_file()
        assert info["has_audio"] is False

    def test_hardcode_preview_allows_blocks_after_preview_window(self, tmp_path):
        src = _make_video(tmp_path / "long.mp4", duration=5.0, with_audio=True)
        out = tmp_path / "preview.mp4"

        info = apply_text_overlay(
            str(src), str(out),
            {"mode": "hardcode", "blocks": _sample_blocks("Late caption", 3.5, 4.8)},
            preview=True,
            preview_seconds=2.0,
        )

        assert out.is_file()
        assert info["duration"] == pytest.approx(2.0, abs=0.4)

    def test_softsub_embeds_por_mov_text_track_and_keeps_audio(self, tmp_path):
        src = _make_video(tmp_path / "src.mp4", duration=3.0, with_audio=True)
        out = tmp_path / "out.mp4"

        info = apply_text_overlay(
            str(src), str(out),
            {"mode": "softsub", "blocks": _sample_blocks("Legenda em português: coração")},
        )

        assert out.is_file()
        assert info["has_audio"] is True
        assert info["subtitle_streams"] >= 1
        assert info["text_overlay"]["mode"] == "softsub"
        assert info["text_overlay"]["language"] == "por"

        meta = probe_media(str(out))
        assert meta["subtitle_streams"] >= 1

    def test_softsub_webm_transcodes_video_to_mp4_with_subtitles(self, tmp_path):
        src = _make_video(
            tmp_path / "src.webm", duration=2.0, with_audio=True,
            vcodec="libvpx-vp9", acodec="libopus",
        )
        out = tmp_path / "out.mp4"

        info = apply_text_overlay(
            str(src), str(out),
            {"mode": "softsub", "blocks": _sample_blocks("WebM UTF-8: ação", 0.0, 1.5)},
        )

        assert out.is_file()
        assert info["has_audio"] is True
        assert info["subtitle_streams"] >= 1

    def test_capacity_error_leaves_no_output(self, tmp_path, monkeypatch):
        src = _make_video(tmp_path / "src.mp4", duration=2.0)
        out = tmp_path / "out.mp4"

        class LowDisk:
            total = 1024
            used = 1000
            free = 24

        monkeypatch.setattr(shutil, "disk_usage", lambda _: LowDisk())
        with pytest.raises(VideoTextCapacityError):
            apply_text_overlay(
                str(src), str(out),
                {"mode": "hardcode", "blocks": _sample_blocks("Disk test", 0.0, 1.0)},
            )
        assert not out.exists()

    def test_timeout_error_leaves_no_output(self, tmp_path):
        src = _make_video(tmp_path / "src.mp4", duration=2.0)
        out = tmp_path / "out.mp4"

        with pytest.raises(VideoTextTimeoutError):
            apply_text_overlay(
                str(src), str(out),
                {"mode": "hardcode", "blocks": _sample_blocks("Timeout test", 0.0, 1.0)},
                timeout_override=0.0,
            )
        assert not out.exists()

    def test_pipeline_integration_with_trim_and_compress(self, tmp_path):
        src = _make_video(tmp_path / "src.mp4", duration=4.0, with_audio=True)
        out = tmp_path / "out.mp4"
        tools = [
            {"procedure": "trim", "params": {"start": 0.5, "end": 3.5}},
            {"procedure": "video_text", "params": {"mode": "hardcode", "blocks": _sample_blocks("Trimmed!", 0.2, 2.5)}},
            {"procedure": "compress", "params": {"quality": "medium"}},
        ]
        validate_tools(tools)
        info = process_video(str(src), str(out), tools)
        assert out.is_file()
        assert info["has_audio"] is True
        assert info["duration"] == pytest.approx(3.0, abs=0.4)
        assert info["text_overlay"]["mode"] == "hardcode"
        assert info["compression"]["quality"] == "medium"

    def test_pipeline_preview_after_trim_validates_against_trimmed_duration(self, tmp_path):
        src = _make_video(tmp_path / "src.mp4", duration=6.0, with_audio=True)
        out = tmp_path / "preview.mp4"
        tools = [
            {"procedure": "trim", "params": {"start": 0.0, "end": 5.0}},
            {"procedure": "video_text", "params": {"mode": "hardcode", "blocks": _sample_blocks("Later", 3.5, 4.5)}},
        ]
        info = process_video(str(src), str(out), tools, preview=True)
        assert out.is_file()
        assert info["duration"] == pytest.approx(3.0, abs=0.4)
