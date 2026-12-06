from reel_radar.download import clean_url


def test_clean_url_drops_tracking_params():
    u = "https://www.instagram.com/reel/Df4foK_BLyW/?utm_source=ig_web_copy_link&fqnt=abc==&avpt=x"
    assert clean_url(u) == "https://www.instagram.com/reel/Df4foK_BLyW/"


def test_clean_url_keeps_plain_post_link():
    assert clean_url(" https://www.instagram.com/p/DgNqqa5CNQX/ ") == "https://www.instagram.com/p/DgNqqa5CNQX/"


def test_image_urls_takes_largest_image_per_slide_and_caps_count():
    from reel_radar.download import MAX_IMAGES, image_urls
    slide = lambda i: {"thumbnails": [{"url": f"s{i}", "width": 150, "height": 150},
                                      {"url": f"b{i}", "width": 1080, "height": 1350}]}
    assert image_urls({"entries": [slide(i) for i in range(9)]}) == [f"b{i}" for i in range(MAX_IMAGES)]
    assert image_urls(slide(0)) == ["b0"]                          # single photo post: no entries
    assert image_urls({"entries": [{"thumbnails": []}]}) == []


def test_slideshow_cmd_one_input_and_one_slot_per_image(tmp_path):
    from reel_radar.download import slideshow_cmd
    imgs = [tmp_path / "a.jpg", tmp_path / "b.jpg"]
    cmd = slideshow_cmd(imgs, tmp_path / "o.mp4")
    assert cmd.count("-loop") == 2 and cmd[-1].endswith("o.mp4")
    assert "concat=n=2:v=1:a=0" in cmd[cmd.index("-filter_complex") + 1]


def test_slideshow_frames_hit_every_slide(tmp_path):
    """Real ffmpeg: 3 differently coloured images -> 3 frames, each a different slide."""
    import shutil
    import subprocess
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    from reel_radar.download import slideshow
    from reel_radar.frames import extract_frames
    imgs = []
    for i, c in enumerate(["red", "green", "blue"]):
        imgs.append(tmp_path / f"{i}.jpg")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={c}:s=320x400", "-frames:v", "1",
                        str(imgs[-1])], check=True)
    frames = extract_frames(slideshow(imgs, tmp_path), n=3)
    assert len(set(frames)) == 3


def test_download_fails_fast_on_a_bad_connection(tmp_path, monkeypatch):
    import pytest
    import yt_dlp

    from reel_radar.download import DownloadError, download_reel
    real, seen = yt_dlp.YoutubeDL, {}

    class Fake:
        def __init__(self, opts):
            seen.update(opts)
            real(opts).close()  # the real yt-dlp accepts these options

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download):
            raise RuntimeError("Connection broken")

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Fake)
    with pytest.raises(DownloadError):
        download_reel("https://www.instagram.com/reel/ABC/", tmp_path)
    assert seen["socket_timeout"] == 30 and seen["retries"] == 2 and seen["fragment_retries"] == 2
