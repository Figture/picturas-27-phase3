"""Tests for video compression (UC-F3-01) integrated into the video worker."""
import hashlib
import shutil
import subprocess
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import compression
from compression import (
    CompressionCapacityError,
    CompressionTimeoutError,
    InvalidCompression,
    build_command,
    compress_video,
    processing_timeout,
    probe_video,
    validate_params,
)
from tests.conftest import make_video
from video_processor import InvalidVideo, PREVIEW_SECONDS, probe, process_video


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_validate_params_levels_and_rejections():
    assert validate_params({}) == "medium"
    for level in ("high", "medium", "small"):
        assert validate_params({"quality": level}) == level
    for bad in (None, "high", [], {"quality": "ultra"}, {"quality": 23}, {"quality": "high", "imgId": "v1"}):
        with pytest.raises(InvalidCompression):
            validate_params(bad)


def test_processing_timeout_formula():
    assert processing_timeout(0) == pytest.approx(60)
    assert processing_timeout(10) == pytest.approx(90)
    assert processing_timeout(600) == pytest.approx(1860)


def test_build_command_profiles(tmp_path):
    src = tmp_path / "in.mp4"
    out = tmp_path / "out.mp4"
    high = build_command(src, out, "high")
    medium = build_command(src, out, "medium")
    small = build_command(src, out, "small")

    assert high[high.index("-crf") + 1] == "23"
    assert high[high.index("-b:a") + 1] == "160k"
    assert medium[medium.index("-crf") + 1] == "28"
    assert medium[medium.index("-b:a") + 1] == "128k"
    assert small[small.index("-crf") + 1] == "32"
    assert small[small.index("-b:a") + 1] == "96k"
    assert "scale=" in small[small.index("-vf") + 1]
    assert "1280" in small[small.index("-vf") + 1] and "720" in small[small.index("-vf") + 1]


def test_probe_rejects_invalid_and_image_inputs(tmp_path):
    corrupt = tmp_path / "corrupt.mp4"
    corrupt.write_bytes(b"not a valid video")
    with pytest.raises(InvalidVideo):
        probe_video(str(corrupt))

    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    with pytest.raises(InvalidVideo):
        probe_video(str(empty))

    png = tmp_path / "image.png"
    Image.new("RGB", (64, 64), "red").save(png)
    with pytest.raises(InvalidVideo):
        probe_video(str(png))

    with pytest.raises(InvalidVideo):
        probe_video(str(tmp_path / "missing.mp4"))


def test_compress_levels_and_720p_cap_without_upscaling(sample_video, tmp_path):
    hd_src = make_video(str(tmp_path / "hd.mp4"), seconds=2, size="1920x1080")
    out_high = tmp_path / "high.mp4"
    out_small = tmp_path / "small.mp4"

    res_high = process_video(hd_src, str(out_high), [{"procedure": "compress", "params": {"quality": "high"}}])
    res_small = process_video(hd_src, str(out_small), [{"procedure": "compress", "params": {"quality": "small"}}])

    assert (res_high["width"], res_high["height"]) == (1920, 1080)
    assert (res_small["width"], res_small["height"]) == (1280, 720)
    assert res_small["video_codec"] == "h264"
    assert res_small["has_audio"] and res_small["audio_codec"] == "aac"

    # Small video (320x240) must not be upscaled
    out_no_upscale = tmp_path / "small_320.mp4"
    res_320 = process_video(sample_video, str(out_no_upscale), [{"procedure": "compress", "params": {"quality": "small"}}])
    assert (res_320["width"], res_320["height"]) == (320, 240)


def test_disk_capacity_check_blocks_before_ffmpeg(sample_video, tmp_path, monkeypatch):
    Usage = namedtuple("usage", ["total", "used", "free"])
    monkeypatch.setattr(shutil, "disk_usage", lambda _: Usage(1000, 999, 1024))
    real_popen = subprocess.Popen

    def guarded_popen(cmd, *args, **kwargs):
        if cmd and cmd[0] == "ffmpeg":
            pytest.fail("ffmpeg should not start")
        return real_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(compression.subprocess, "Popen", guarded_popen)

    out = tmp_path / "out.mp4"
    with pytest.raises(CompressionCapacityError, match="disk space"):
        process_video(sample_video, str(out), [{"procedure": "compress", "params": {"quality": "medium"}}])
    assert not out.exists()


def test_timeout_kills_process_and_leaves_no_partial_output(sample_video, tmp_path):
    out = tmp_path / "out.mp4"
    out.write_bytes(b"previous")
    with pytest.raises(CompressionTimeoutError, match="time limit"):
        compress_video(sample_video, str(out), {"quality": "high"}, timeout_override=0.001)
    assert out.read_bytes() == b"previous"
    assert not list(tmp_path.glob("compress-*"))


def test_non_smaller_mp4_keeps_original_and_sets_warning(tmp_path, monkeypatch):
    # Create an already small low-bitrate H.264/AAC MP4, or simulate larger compressed size.
    src = make_video(str(tmp_path / "tiny.mp4"), seconds=2, size="320x240")
    src_hash = _sha256(src)
    src_size = Path(src).stat().st_size

    real_probe_video = compression.probe_video

    def fake_probe_video(path):
        info = real_probe_video(path)
        if Path(path).name == "partial.mp4":
            info["size_bytes"] = src_size + 50000
        return info

    monkeypatch.setattr(compression, "probe_video", fake_probe_video)
    out = tmp_path / "out.mp4"
    res = process_video(src, str(out), [{"procedure": "compress", "params": {"quality": "high"}}])

    assert _sha256(str(out)) == src_hash
    assert res["compression"]["kept_original"] is True
    assert res["compression"]["final_size_bytes"] == src_size
    assert res["compression"]["warning"]


def test_non_smaller_mov_keeps_valid_mp4_with_warning(silent_video, tmp_path, monkeypatch):
    src_size = Path(silent_video).stat().st_size
    real_probe_video = compression.probe_video

    def fake_probe_video(path):
        info = real_probe_video(path)
        if Path(path).name == "partial.mp4":
            info["size_bytes"] = src_size + 50000
        return info

    monkeypatch.setattr(compression, "probe_video", fake_probe_video)
    out = tmp_path / "out.mp4"
    res = process_video(silent_video, str(out), [{"procedure": "compress", "params": {"quality": "high"}}])

    assert "mp4" in res["format_name"]
    assert res["video_codec"] == "h264"
    assert res["compression"]["kept_original"] is False
    assert res["compression"]["warning"]


def test_failure_preserves_existing_output_and_original(sample_video, tmp_path):
    src_hash = _sha256(sample_video)
    out = tmp_path / "out.mp4"
    out.write_bytes(b"existing-result")

    def boom(pct):
        if pct >= 0:
            raise RuntimeError("abort")

    with pytest.raises(RuntimeError, match="abort"):
        process_video(sample_video, str(out), [{"procedure": "compress", "params": {"quality": "medium"}}],
                      progress_cb=boom)
    assert out.read_bytes() == b"existing-result"
    assert _sha256(sample_video) == src_hash
    assert not list(tmp_path.glob("compress-*"))


def test_pipeline_composition_progress_and_preview(sample_video, tmp_path, monkeypatch):
    import subtitles
    monkeypatch.setattr(
        subtitles, "speech_model",
        lambda: SimpleNamespace(transcribe=lambda *a, **k: (iter([SimpleNamespace(start=0.2, end=1.5, text="Hi")]), None)),
    )

    progress = []
    out = tmp_path / "composed.mp4"
    tools = [
        {"procedure": "trim", "params": {"start": 0.5, "end": 3.5}},
        {"procedure": "brightness", "params": {"brightness": 1.1}},
        {"procedure": "subtitles", "params": {}},
        {"procedure": "compress", "params": {"quality": "medium"}},
    ]
    res = process_video(sample_video, str(out), tools, progress_cb=progress.append)
    assert res["duration"] == pytest.approx(3.0, abs=0.2)
    assert res["video_codec"] == "h264"
    assert res["has_audio"]
    assert res["compression"]["quality"] == "medium"
    assert progress == sorted(progress) and progress[-1] == 100

    # Preview only encodes PREVIEW_SECONDS
    prev_out = tmp_path / "preview.mp4"
    prev_res = process_video(sample_video, str(prev_out), [{"procedure": "compress", "params": {"quality": "medium"}}],
                             preview=True)
    assert prev_res["duration"] == pytest.approx(min(PREVIEW_SECONDS, 4.0), abs=0.2)
    assert probe(str(prev_out))["video_codec"] == "h264"


def test_compress_followed_by_extract_frames(sample_video, tmp_path):
    out = tmp_path / "frames.mp4"
    res = process_video(sample_video, str(out), [
        {"procedure": "compress", "params": {"quality": "medium"}},
        {"procedure": "extract_frames", "params": {"mode": "count", "count": 2, "format": "png"}},
    ])
    assert res["output_type"] == "frames"
    assert len(res["frames"]) == 2
