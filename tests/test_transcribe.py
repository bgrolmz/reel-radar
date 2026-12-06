import numpy as np

from reel_radar import transcribe as tr


def test_no_audio_returns_empty_without_loading_model(monkeypatch, tmp_path):
    monkeypatch.setattr(tr, "load_audio", lambda p: np.zeros(0, dtype=np.float32))
    monkeypatch.setattr(tr, "_load_model", lambda size: (_ for _ in ()).throw(AssertionError("loaded")))
    assert tr.transcribe(tmp_path / "v.mp4") == ""


def test_joins_segments(monkeypatch, tmp_path):
    class Seg:
        def __init__(self, t):
            self.text = t

    class Model:
        def transcribe(self, audio, vad_filter):
            return iter([Seg(" merhaba "), Seg("dünya ")]), None

    monkeypatch.setattr(tr, "load_audio", lambda p: np.ones(10, dtype=np.float32))
    monkeypatch.setattr(tr, "_load_model", lambda size: Model())
    assert tr.transcribe(tmp_path / "v.mp4") == "merhaba dünya"


def test_silent_video_without_audio_stream_is_empty_not_error(tmp_path):
    import shutil
    import subprocess
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    from reel_radar.transcribe import transcribe
    v = tmp_path / "silent.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=black:s=64x64:d=1", "-pix_fmt", "yuv420p",
                    str(v)], check=True)
    assert transcribe(v) == ""
