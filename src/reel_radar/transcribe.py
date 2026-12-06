"""Speech-to-text on this computer with faster-whisper (open-source Whisper; no API, no quota).

The transcript comes from our code, not from the LLM, so it survives even when every LLM provider fails.
"""
import os
from functools import lru_cache
from pathlib import Path

DEFAULT_WHISPER_MODEL = "small"  # ~0.5 GB download once; good Turkish+English on CPU


class TranscribeError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _load_model(size: str):
    from faster_whisper import WhisperModel  # lazy: heavy import

    # CPU + int8: works on any laptop without CUDA setup; a 60 s reel takes a few seconds.
    return WhisperModel(size, device="cpu", compute_type="int8")


SAMPLE_RATE = 16_000  # Whisper expects 16 kHz mono
MAX_SPEECH_S = 600     # long videos: only the first 10 min are transcribed (Whisper runs at ~0.45x real time
                       # on this laptop, 29 Nov 2026: a 97 s reel took 43 s; 10 min ~ 4-5 min, not an hour)


def load_audio(video_path: Path, max_s: float = MAX_SPEECH_S):
    """Decode the mp4's audio with ffmpeg into a float32 array.

    faster-whisper's own decoder passes `metadata_errors` to PyAV, which PyAV 19 removed
    (28 Nov 2026), so we decode with ffmpeg instead. Returns an empty array if there is no audio.
    """
    import subprocess

    import numpy as np

    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(video_path),
           "-t", str(max_s), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, check=True, timeout=120).stdout
    except FileNotFoundError as exc:
        raise TranscribeError("ffmpeg is not installed or not on PATH") from exc
    except subprocess.CalledProcessError as exc:
        err = exc.stderr.decode(errors="ignore")
        if "does not contain any stream" in err:  # silent video (photo-post slideshow): no speech, not an error
            return np.zeros(0, dtype=np.float32)
        raise TranscribeError(f"ffmpeg failed: {err[:200]}") from exc
    return np.frombuffer(out, dtype=np.float32)


def transcribe(video_path: Path, model_size: str | None = None) -> str:
    """Return spoken text ("" if the reel has no speech or no audio track)."""
    size = model_size or os.getenv("WHISPER_MODEL", DEFAULT_WHISPER_MODEL)
    audio = load_audio(video_path)
    if audio.size == 0:
        return ""
    try:
        segments, _info = _load_model(size).transcribe(audio, vad_filter=True)
        return " ".join(s.text.strip() for s in segments).strip()
    except Exception as exc:
        raise TranscribeError(f"transcription failed: {exc}") from exc
