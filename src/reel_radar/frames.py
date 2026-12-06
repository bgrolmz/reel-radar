"""Pull a few evenly spaced still frames out of a video with ffmpeg.

Used for models that accept images but not video (or where video needs a paid balance:
OpenRouter asks for >= $1 balance for any video input, even on free models, 28 Nov 2026).
"""
import subprocess
import tempfile
from pathlib import Path

DEFAULT_FRAMES = 6
FRAME_WIDTH = 512  # enough to read on-screen text, small enough to keep requests light


class FrameError(RuntimeError):
    pass


def video_duration(video_path: Path) -> float:
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration",
           "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)]
    try:
        out = subprocess.run(cmd, capture_output=True, check=True, timeout=60, text=True).stdout
        return float(out.strip())
    except FileNotFoundError as exc:
        raise FrameError("ffprobe is not installed or not on PATH") from exc
    except (subprocess.CalledProcessError, ValueError) as exc:
        raise FrameError(f"could not read video duration: {exc}") from exc


def trim_video(video_path: Path, seconds: float, out: Path) -> Path:
    """First `seconds` of the video as a new file (stream copy: no re-encode, takes ~1 s)."""
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video_path), "-t", str(seconds),
           "-c", "copy", str(out)]
    try:
        subprocess.run(cmd, capture_output=True, check=True, timeout=120)
    except FileNotFoundError as exc:
        raise FrameError("ffmpeg is not installed or not on PATH") from exc
    except subprocess.CalledProcessError as exc:
        raise FrameError(f"ffmpeg trim failed: {exc.stderr.decode(errors='ignore')[:200]}") from exc
    return out


def frame_times(duration: float, n: int) -> list[float]:
    """Midpoints of n equal slices: never the very first/last frame (often black or a logo)."""
    if duration <= 0 or n <= 0:
        return []
    step = duration / n
    return [round(step * (i + 0.5), 2) for i in range(n)]


def extract_frames(video_path: Path, n: int = DEFAULT_FRAMES) -> list[bytes]:
    """Return n JPEG images (bytes) spread across the video."""
    times = frame_times(video_duration(video_path), n)
    frames = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, t in enumerate(times):
            out = Path(tmp) / f"{i}.jpg"
            cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(t), "-i", str(video_path),
                   "-frames:v", "1", "-vf", f"scale={FRAME_WIDTH}:-2", "-q:v", "4", str(out)]
            try:
                subprocess.run(cmd, capture_output=True, check=True, timeout=60)
            except subprocess.CalledProcessError as exc:
                raise FrameError(f"ffmpeg frame grab failed: {exc.stderr.decode(errors='ignore')[:200]}") from exc
            if out.exists():
                frames.append(out.read_bytes())
    if not frames:
        raise FrameError("no frames extracted")
    return frames
