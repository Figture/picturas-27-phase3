"""Tests for Tools/video/audio.py and audio integration in video_processor.py."""
import subprocess
from pathlib import Path

import pytest

from audio import (
    AudioNotFoundError,
    InvalidAudio,
    manage_audio,
    probe_media,
    resolve_replacement_audio,
    validate_params,
)
from video_processor import process_video, validate_tools


def _make_video(path: Path, duration: float = 2.0, with_audio: bool = True, audio_codec: str = "aac") -> Path:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c=blue:s=320x240:d={duration}:r=25",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if with_audio:
        if audio_codec == "aac":
            cmd += ["-c:a", "aac", "-b:a", "96k"]
        elif audio_codec == "mp3":
            cmd += ["-c:a", "libmp3lame", "-b:a", "96k"]
        else:
            cmd += ["-c:a", audio_codec]
    else:
        cmd += ["-an"]
    cmd.append(str(path))
    subprocess.run(cmd, check=True)
    return path


def _make_audio(path: Path, duration: float = 1.0, frequency: int = 660) -> Path:
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"sine=frequency={frequency}:duration={duration}",
        "-c:a", "aac", "-b:a", "96k", str(path),
    ]
    subprocess.run(cmd, check=True)
    return path


class TestValidation:
    def test_valid_remove_and_extract(self):
        assert validate_params({"mode": "remove"}) == {"mode": "remove"}
        assert validate_params({"mode": "extract"}) == {"mode": "extract"}

    def test_valid_replace(self):
        spec = validate_params({
            "mode": "replace",
            "audioFile": "track.m4a",
            "audioStartSeconds": 0.5,
            "audioEndSeconds": 2.0,
        })
        assert spec == {
            "mode": "replace",
            "audioFile": "track.m4a",
            "audioStartSeconds": 0.5,
            "audioEndSeconds": 2.0,
        }

    def test_rejects_invalid_mode_and_img_id(self):
        with pytest.raises(InvalidAudio):
            validate_params({"mode": "mute"})
        with pytest.raises(InvalidAudio):
            validate_params({"mode": "remove", "imgId": "123"})
        with pytest.raises(InvalidAudio):
            validate_params("remove")

    def test_rejects_path_traversal_and_bad_extension(self):
        with pytest.raises(InvalidAudio):
            validate_params({"mode": "replace", "audioFile": "../secret.mp3"})
        with pytest.raises(InvalidAudio):
            validate_params({"mode": "replace", "audioFile": "/etc/passwd.mp3"})
        with pytest.raises(InvalidAudio):
            validate_params({"mode": "replace", "audioFile": "script.sh"})
        with pytest.raises(InvalidAudio):
            validate_params({"mode": "replace"})

    def test_pipeline_ordering_rules(self):
        # extract after remove is invalid
        with pytest.raises(InvalidAudio, match="after audio removal"):
            validate_tools([
                {"procedure": "audio", "params": {"mode": "remove"}},
                {"procedure": "audio", "params": {"mode": "extract"}},
            ])
        # extract must be terminal
        with pytest.raises(InvalidAudio, match="end of the pipeline"):
            validate_tools([
                {"procedure": "audio", "params": {"mode": "extract"}},
                {"procedure": "brightness", "params": {"brightness": 1.2}},
            ])
        # extract and extract_frames are mutually exclusive
        with pytest.raises(InvalidAudio, match="cannot be used together"):
            validate_tools([
                {"procedure": "audio", "params": {"mode": "extract"}},
                {"procedure": "extract_frames", "params": {"mode": "count", "count": 2, "format": "png"}},
            ])
        # remove followed by brightness is valid
        validate_tools([
            {"procedure": "audio", "params": {"mode": "remove"}},
            {"procedure": "brightness", "params": {"brightness": 1.2}},
        ])


class TestAudioModes:
    def test_remove_strips_audio(self, tmp_path):
        src = _make_video(tmp_path / "with_audio.mp4", duration=2.0, with_audio=True)
        out = tmp_path / "no_audio.mp4"
        events = []
        info = manage_audio(str(src), str(out), {"mode": "remove"}, progress_cb=events.append)
        assert out.is_file()
        assert info["has_audio"] is False
        assert info["audio"]["mode"] == "remove"
        assert info["audio"]["had_audio"] is True
        assert events[-1] == 100

    def test_remove_succeeds_without_audio(self, tmp_path):
        src = _make_video(tmp_path / "silent.mp4", duration=2.0, with_audio=False)
        out = tmp_path / "still_silent.mp4"
        info = manage_audio(str(src), str(out), {"mode": "remove"})
        assert out.is_file()
        assert info["has_audio"] is False
        assert info["audio"]["had_audio"] is False

    def test_extract_remuxes_aac_to_m4a(self, tmp_path):
        src = _make_video(tmp_path / "aac.mp4", duration=2.0, with_audio=True, audio_codec="aac")
        out = tmp_path / "extracted.mp4"
        info = manage_audio(str(src), str(out), {"mode": "extract"})
        assert info["output_type"] == "audio"
        assert info["output_path"].endswith(".m4a")
        assert Path(info["output_path"]).is_file()
        assert info["audio_codec"] == "aac"
        assert info["audio"]["remuxed"] is True

    def test_extract_transcodes_non_aac_to_m4a(self, tmp_path):
        src = _make_video(tmp_path / "mp3.mkv", duration=2.0, with_audio=True, audio_codec="mp3")
        out = tmp_path / "extracted.m4a"
        info = manage_audio(str(src), str(out), {"mode": "extract"})
        assert info["output_type"] == "audio"
        assert out.is_file()
        assert info["audio_codec"] == "aac"
        assert info["audio"]["remuxed"] is False

    def test_extract_fails_when_no_audio_track(self, tmp_path):
        src = _make_video(tmp_path / "silent.mp4", duration=2.0, with_audio=False)
        out = tmp_path / "extracted.m4a"
        with pytest.raises(AudioNotFoundError, match="no audio track"):
            manage_audio(str(src), str(out), {"mode": "extract"})
        assert not out.exists()

    def test_replace_shorter_audio_is_padded_to_video_duration(self, tmp_path):
        src_dir = tmp_path / "src"
        audio_dir = src_dir / "audio"
        audio_dir.mkdir(parents=True)
        src = _make_video(src_dir / "video.mp4", duration=2.0, with_audio=True)
        _make_audio(audio_dir / "short.m4a", duration=0.8)
        out = tmp_path / "out" / "replaced.mp4"

        resolved = resolve_replacement_audio(str(src), "short.m4a")
        assert resolved.is_file()

        info = manage_audio(
            str(src), str(out), {"mode": "replace", "audioFile": "short.m4a"}
        )
        assert out.is_file()
        assert info["has_audio"] is True
        assert info["audio_codec"] == "aac"
        meta = probe_media(str(out))
        assert abs(meta["duration"] - 2.0) < 0.25

    def test_replace_longer_audio_is_trimmed_to_video_duration(self, tmp_path):
        src_dir = tmp_path / "src"
        audio_dir = src_dir / "audio"
        audio_dir.mkdir(parents=True)
        src = _make_video(src_dir / "video.mp4", duration=1.5, with_audio=False)
        _make_audio(audio_dir / "long.m4a", duration=4.0)
        out = tmp_path / "out" / "replaced.mp4"

        info = manage_audio(
            str(src), str(out),
            {"mode": "replace", "audioFile": "long.m4a", "audioStartSeconds": 0.5},
        )
        assert out.is_file()
        assert info["has_audio"] is True
        meta = probe_media(str(out))
        assert abs(meta["duration"] - 1.5) < 0.25

    def test_process_video_pipeline_with_brightness_then_extract(self, tmp_path):
        src = _make_video(tmp_path / "video.mp4", duration=1.5, with_audio=True)
        out = tmp_path / "result.mp4"
        info = process_video(
            str(src), str(out),
            [
                {"procedure": "brightness", "params": {"brightness": 1.1}},
                {"procedure": "audio", "params": {"mode": "extract"}},
            ],
        )
        assert info["output_type"] == "audio"
        assert info["output_path"].endswith(".m4a")
        assert Path(info["output_path"]).is_file()
