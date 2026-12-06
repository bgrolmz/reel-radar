"""Download a reel video with yt-dlp (same run as analysis: CDN links expire).

Photo and carousel posts have no video. Their images are turned into a short slideshow mp4 so the rest of
the pipeline (frames, Gemini video, Whisper) works unchanged: one image per frame slot, no audio.
"""
import subprocess
from pathlib import Path

MAX_IMAGES = 6           # = frames.DEFAULT_FRAMES: each slide lands on exactly one frame
SECONDS_PER_IMAGE = 2
SLIDE_W, SLIDE_H = 1080, 1350  # Instagram portrait post size; other shapes are padded, not cropped


class DownloadError(RuntimeError):
    pass


def clean_url(url: str) -> str:
    """Drop query/fragment: Instagram share links carry tracking tokens we don't need or want to store."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme or "https", parts.netloc, parts.path, "", ""))


def is_direct_video(url: str) -> bool:
    """Webhook reels can arrive as a CDN video link instead of an instagram.com page."""
    from urllib.parse import urlsplit

    host = urlsplit(url).netloc.lower()
    if not host:
        return True  # local copy saved at pull time (data/media/...)
    return not (host == "instagram.com" or host.endswith(".instagram.com"))


def download_direct(url: str, dest_dir: Path) -> Path:
    import httpx

    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / "reel.mp4"
    try:
        with httpx.stream("GET", url, timeout=120, follow_redirects=True) as r:
            r.raise_for_status()
            ctype = r.headers.get("content-type", "")
            if ctype.startswith("image/"):
                path = dest_dir / "img0.jpg"  # photo post shared from the app: becomes a 1-slide video
            elif not ctype.startswith("video/"):
                raise DownloadError(f"No video formats: shared post is {ctype or 'not a video'}")
            with path.open("wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
    except httpx.HTTPError as exc:
        raise DownloadError(f"could not download video link (may have expired): {exc}") from exc
    return slideshow([path], dest_dir) if path.suffix == ".jpg" else path


def slideshow_cmd(images: list[Path], out: Path) -> list[str]:
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    for img in images:
        cmd += ["-loop", "1", "-t", str(SECONDS_PER_IMAGE), "-i", str(img)]
    fit = (f"scale={SLIDE_W}:{SLIDE_H}:force_original_aspect_ratio=decrease,"
           f"pad={SLIDE_W}:{SLIDE_H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=10")
    chains = [f"[{i}]{fit}[v{i}]" for i in range(len(images))]
    joined = "".join(f"[v{i}]" for i in range(len(images)))
    graph = ";".join(chains) + f";{joined}concat=n={len(images)}:v=1:a=0,format=yuv420p"
    return cmd + ["-filter_complex", graph, str(out)]


def slideshow(images: list[Path], dest_dir: Path) -> Path:
    """Images -> silent mp4, SECONDS_PER_IMAGE each."""
    out = dest_dir / "post.mp4"
    try:
        subprocess.run(slideshow_cmd(images, out), capture_output=True, check=True, timeout=180)
    except FileNotFoundError as exc:
        raise DownloadError("ffmpeg is not installed or not on PATH") from exc
    except subprocess.CalledProcessError as exc:
        raise DownloadError(f"slideshow failed: {exc.stderr.decode(errors='ignore')[:200]}") from exc
    return out


def image_urls(info: dict) -> list[str]:
    """Largest image of the post, or of each carousel slide (yt-dlp metadata, no video formats)."""
    def best(entry: dict) -> str | None:
        thumbs = [t for t in entry.get("thumbnails") or [] if t.get("url")]
        if not thumbs:
            return None
        return max(thumbs, key=lambda t: ((t.get("width") or 0) * (t.get("height") or 0),
                                          t.get("preference") or 0))["url"]
    entries = info.get("entries") or [info]
    return [u for u in (best(e) for e in entries if e) if u][:MAX_IMAGES]


def download_photo_post(url: str, dest_dir: Path) -> tuple[Path, str]:
    """Photo/carousel post -> (slideshow mp4, caption with a note for the model)."""
    import httpx
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL({"quiet": True, "ignore_no_formats_error": True, "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        raise DownloadError(f"could not read photo post {url}: {exc}") from exc
    urls = image_urls(info)
    if not urls:
        raise DownloadError(f"No video formats and no images in {url}")
    images = []
    try:
        for i, u in enumerate(urls):
            r = httpx.get(u, timeout=60, follow_redirects=True)
            r.raise_for_status()
            images.append(dest_dir / f"img{i}.jpg")
            images[-1].write_bytes(r.content)
    except httpx.HTTPError as exc:
        raise DownloadError(f"could not download post images: {exc}") from exc
    entries = info.get("entries") or [info]
    caption = next((e.get("description") for e in [info, *entries] if e and e.get("description")), "") or ""
    note = (f"[Fotoğraf gönderisi, {len(images)} görsel: kareler gönderinin slaytlarıdır, sırayla; "
            f"konuşma yok, metin görsellerde ve açıklamada.]")
    return slideshow(images, dest_dir), f"{note}\n{caption.strip()}"


def download_reel(url: str, dest_dir: Path) -> tuple[Path, str]:
    """Return (video_path, caption). Caption may be empty."""
    if is_direct_video(url):
        if Path(url).is_file():
            return Path(url), ""
        return download_direct(url, dest_dir), ""
    import yt_dlp  # lazy: keeps imports light

    url = clean_url(url)
    dest_dir.mkdir(parents=True, exist_ok=True)
    opts = {
        "outtmpl": str(dest_dir / "%(id)s.%(ext)s"),
        "format": "mp4/best",
        "quiet": True,
        "noprogress": True,
        "noplaylist": True,
        # 6 Dec 2026: a reset connection hung one reel for 59 min (yt-dlp default: 10 retries, unbounded waits)
        # and the tick missed two runs. Fail fast instead; the reel is retried on a later tick.
        "socket_timeout": 30,
        "retries": 2,
        "fragment_retries": 2,
        "retry_sleep_functions": {"http": lambda n: 5, "fragment": lambda n: 5},
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = Path(ydl.prepare_filename(info))
    except Exception as exc:  # yt-dlp raises many types
        if "No video formats" in str(exc):
            return download_photo_post(url, dest_dir)
        raise DownloadError(f"could not download {url}: {exc}") from exc
    if not path.exists():
        raise DownloadError(f"download finished but file missing: {path}")
    caption = (info.get("description") or info.get("title") or "").strip()
    return path, caption
