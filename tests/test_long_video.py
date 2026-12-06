"""Long reels (>3 min): every step has an upper bound so one long video cannot time out the whole run."""
import shutil
import subprocess
from pathlib import Path

import pytest

from reel_radar.analyze import MAX_TRANSCRIPT_CHARS, build_prompt, clip_transcript
from reel_radar.frames import video_duration
from reel_radar.pipeline import long_video_note
from reel_radar.providers import upload_path
from reel_radar.transcribe import load_audio, SAMPLE_RATE


def need_ffmpeg():
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")


def make_video(path: Path, seconds: int) -> Path:
    """Small test video with a sine tone, made by ffmpeg (no download)."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=gray:s=64x64:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-shortest",
                    "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def test_short_transcript_unchanged_long_one_clipped_with_marker():
    assert clip_transcript("kısa metin") == "kısa metin"
    long = "kelime " * 3000  # 21000 chars
    out = clip_transcript(long)
    assert len(out) < MAX_TRANSCRIPT_CHARS + 100
    assert "transkript kısaltıldı" in out and "21000" in out
    assert "transkript kısaltıldı" in build_prompt(transcript=long)


def test_whisper_reads_only_the_first_part(tmp_path):
    need_ffmpeg()
    video = make_video(tmp_path / "v.mp4", 6)
    audio = load_audio(video, max_s=2)
    assert abs(audio.size / SAMPLE_RATE - 2) < 0.1


def test_gemini_gets_short_video_whole_and_long_video_trimmed(tmp_path):
    need_ffmpeg()
    video = make_video(tmp_path / "v.mp4", 6)
    assert upload_path(video, tmp_path, max_s=10) == video
    trimmed = upload_path(video, tmp_path, max_s=2)
    assert trimmed != video and video_duration(trimmed) < 3
    # unreadable file: sent as is rather than failing the reel
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(b"not a video")
    assert upload_path(bad, tmp_path, max_s=2) == bad


def test_note_only_for_long_videos():
    assert long_video_note(Path("x.mp4"), duration=90) == ""
    five = long_video_note(Path("x.mp4"), duration=300)
    assert "5.0 dk" in five and "tamamı" in five and "ilk 3 dakika" in five
    assert "ilk 10 dakikası" in long_video_note(Path("x.mp4"), duration=900)
    assert long_video_note(Path("does-not-exist.mp4")) == ""  # unknown length: no note, no crash
