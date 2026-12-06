"""LLM providers that watch a reel video and return JSON text.

Each provider has .name and .analyze(video_path, prompt) -> str (raw JSON text).
analyze.py tries them in order; any error moves on to the next one.
"""
import base64
import os
import tempfile
import time
from pathlib import Path

from .schema import ReelAnalysis

REQUEST_TIMEOUT_S = 180  # a stuck request hung 30+ min without a limit (28 Nov 2026)
MAX_VIDEO_S = 180        # Gemini gets at most the first 3 min: ~300 tokens per video second, longer = slow/quota


class ProviderError(RuntimeError):
    pass


def one_line(exc) -> str:
    """A provider's error on one line, so 'all providers failed' keeps one line per provider
    (Gemini's quota message runs over several lines; pipeline.quota_exhausted reads it per line)."""
    return " ".join(str(exc).split())


def upload_path(video_path: Path, tmp_dir: Path, max_s: float = MAX_VIDEO_S) -> Path:
    """The video itself, or its first max_s seconds if longer. Any ffprobe/ffmpeg problem: send it whole."""
    from .frames import FrameError, trim_video, video_duration

    try:
        if video_duration(video_path) <= max_s:
            return video_path
        return trim_video(video_path, max_s, tmp_dir / "first_part.mp4")
    except FrameError:
        return video_path


class GeminiProvider:
    """Google Gemini: uploads the video, asks for schema-constrained JSON, deletes the upload."""

    def __init__(self, model: str, client=None):
        self.model = model
        self.name = f"gemini|{model}"
        self._client = client

    def _get_client(self):
        if self._client is None:
            from google import genai
            from google.genai import types

            key = os.getenv("GEMINI_API_KEY")
            if not key:
                raise ProviderError("GEMINI_API_KEY is not set")
            self._client = genai.Client(
                api_key=key, http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_S * 1000)
            )
        return self._client

    @staticmethod
    def _state(f) -> str:
        return getattr(f.state, "name", str(f.state))

    def _wait_until_active(self, client, f, timeout: float = 120.0, poll: float = 2.0):
        deadline = time.monotonic() + timeout
        while self._state(f) == "PROCESSING":
            if time.monotonic() > deadline:
                raise ProviderError("Gemini file processing timed out")
            time.sleep(poll)
            f = client.files.get(name=f.name)
        if self._state(f) != "ACTIVE":
            raise ProviderError(f"Gemini file not usable, state={self._state(f)}")
        return f

    def analyze(self, video_path: Path, prompt: str) -> str:
        from google.genai import errors as genai_errors
        from google.genai import types

        client = self._get_client()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                uploaded = client.files.upload(file=str(upload_path(video_path, Path(tmp))))
        except genai_errors.APIError as exc:
            raise ProviderError(f"Gemini upload error {exc.code}: {exc.message}") from exc
        except Exception as exc:  # upload timeout / dropped connection must not stop the tick either
            raise ProviderError(f"Gemini upload failed: {one_line(exc)[:200]}") from exc
        try:
            ready = self._wait_until_active(client, uploaded)
            response = client.models.generate_content(
                model=self.model,
                contents=[ready, prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ReelAnalysis,
                    temperature=0.2,
                ),
            )
        except genai_errors.APIError as exc:  # 503 overload, 429 quota, 403/404 no access
            raise ProviderError(f"Gemini API error {exc.code}: {exc.message}") from exc
        except ProviderError:
            raise
        except Exception as exc:  # read timeout, dropped connection (6 Dec 2026: crashed a whole tick)
            raise ProviderError(f"Gemini request failed: {one_line(exc)[:200]}") from exc
        finally:
            try:
                client.files.delete(name=uploaded.name)  # don't leave videos on Google's side
            except Exception:
                pass
        if not response.text:
            raise ProviderError("Gemini returned no text")
        return response.text

    def complete(self, prompt: str) -> str:
        """Text-only JSON request (research layer)."""
        from google.genai import errors as genai_errors
        from google.genai import types

        try:
            response = self._get_client().models.generate_content(
                model=self.model, contents=[prompt],
                config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.2),
            )
        except genai_errors.APIError as exc:
            raise ProviderError(f"Gemini API error {exc.code}: {exc.message}") from exc
        except Exception as exc:  # read timeout, dropped connection
            raise ProviderError(f"Gemini request failed: {one_line(exc)[:200]}") from exc
        if not response.text:
            raise ProviderError("Gemini returned no text")
        return response.text


class OpenAICompatProvider:
    """Any OpenAI-style /chat/completions API (OpenRouter today).

    mode="video": the whole mp4 as a base64 `video_url` part (OpenRouter needs >= $1 balance).
    mode="frames": a few JPEG stills as `image_url` parts; works on a free, zero-balance account.
    Speech comes from our own transcript in the prompt, so frames mode loses little.
    """

    def __init__(self, name: str, base_url: str, key_env: str, model: str, mode: str = "frames",
                 http=None, frame_grabber=None, max_frames: int | None = None, key_fn=None):
        if mode not in ("video", "frames"):
            raise ValueError(f"unknown mode {mode!r}")
        self.model, self.mode = model, mode
        self.name = f"{name}|{model}|{mode}"
        self.base_url = base_url.rstrip("/")
        self.key_env = key_env
        self.max_frames = max_frames  # small free tiers (GitHub, Groq) cap tokens per request; images are costly
        self._key_fn = key_fn or (lambda: os.getenv(key_env))
        self._http = http  # injectable for tests (needs .post(url, headers=, json=, timeout=))
        self._frame_grabber = frame_grabber  # injectable for tests

    def _media_parts(self, video_path: Path) -> list[dict]:
        if self.mode == "video":
            data = base64.b64encode(Path(video_path).read_bytes()).decode()
            return [{"type": "video_url", "video_url": {"url": "data:video/mp4;base64," + data}}]
        grab = self._frame_grabber
        if grab is None:
            from .frames import extract_frames as grab
        try:
            frames = grab(video_path, self.max_frames) if self.max_frames else grab(video_path)
        except Exception as exc:  # FrameError, ffmpeg missing...
            raise ProviderError(f"{self.name} frame extraction failed: {exc}") from exc
        return [{"type": "image_url",
                 "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(f).decode()}}
                for f in frames]

    def analyze(self, video_path: Path, prompt: str) -> str:
        key = self._key_fn()
        if not key:
            raise ProviderError(f"{self.key_env} is not set")
        media = self._media_parts(video_path)
        return self._chat([{"type": "text", "text": prompt}, *media])

    def complete(self, prompt: str) -> str:
        """Text-only JSON request (research layer)."""
        return self._chat([{"type": "text", "text": prompt}])

    def _chat(self, content: list[dict]) -> str:
        key = self._key_fn()
        if not key:
            raise ProviderError(f"{self.key_env} is not set")
        if self._http is None:
            import httpx

            self._http = httpx
        body = {
            "model": self.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": content}],
        }
        try:
            r = self._http.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json=body,
                timeout=REQUEST_TIMEOUT_S,
            )
        except Exception as exc:  # timeouts, connection errors
            raise ProviderError(f"{self.name} request failed: {exc}") from exc
        if r.status_code != 200:
            raise ProviderError(f"{self.name} HTTP {r.status_code}: {r.text[:200]}")
        try:
            payload = r.json()
            if "error" in payload:  # OpenRouter can return 200 with an error object
                raise ProviderError(f"{self.name} error: {str(payload['error'])[:200]}")
            text = payload["choices"][0]["message"]["content"] or ""
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"{self.name} unexpected response: {str(exc)[:200]}") from exc
        return _strip_code_fence(text)


def _strip_code_fence(text: str) -> str:
    """Some models wrap JSON in ```json ... ``` even when asked not to."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


OPENROUTER_URL = "https://openrouter.ai/api/v1"
GROQ_URL = "https://api.groq.com/openai/v1"

# Optional extra free quota (5 Dec 2026), used only when its key is in .env. Skipped in build_chain otherwise,
# so a missing key never shows up as an error (that would also stop quota_exhausted() from seeing
# "all providers said 429").
# - Groq: free key from console.groq.com; qwen/qwen3.8-27b, 1K requests/day but ~7K input tokens/minute.
#   Tested 5 Dec on a reel: the analyze prompt alone is ~5-6K tokens, + 2 frames (~2K each) -> HTTP 413.
#   So Groq is NOT in the video chain; it is only used for text-only work (X posts, deepen), where the prompt fits.
#   qwen also allows only 1000 output tokens/minute and a Turkish analysis is ~2000 -> fails. openai/gpt-oss-120b has
#   no such cap (8K tokens/minute in+out, 1K requests/day), so the text chain uses it. ~1 call/min: radar_tick runs
#   the X lane with --pause 65.
# GitHub Models was tried the same day: models.github.ai answers every request with a plain "OK" (no JSON),
# so it is not usable.
OPTIONAL = {
    "groq": (GROQ_URL, "GROQ_API_KEY", None),
}

# Tried in order. Checked on a zero-balance free OpenRouter account (28 Nov 2026):
# - video input on any model -> HTTP 402 (needs >= $1 balance), so OpenRouter runs in frames mode
# - nvidia/nemotron-3.5-super-vl:free answered with frames; gemma-4 :free was rate-limited upstream
# - Gemini (video) gave 503 for weeks on a free key; kept last as a fallback
DEFAULT_CHAIN = (
    "openrouter|nvidia/nemotron-3.5-super-vl:free|frames,"
    "openrouter|google/gemma-4-31b-it:free|frames,"
    "gemini|gemini-3.6-flash,"
    "gemini|gemini-3.1-flash-lite"  # separate daily quota: still answers when the others are used up
)


def build_chain(spec: str | None = None) -> list:
    """Parse "provider|model[|mode[:frames]],..." (model ids may contain ':' so '|' separates)."""
    spec = spec or os.getenv("ANALYZE_CHAIN", DEFAULT_CHAIN)
    chain = []
    for item in (s.strip() for s in spec.split(",")):
        if not item:
            continue
        provider, model, *rest = item.split("|") + [""]
        mode, _, n = (rest[0] or "frames").partition(":")
        max_frames = int(n) if n else None
        if provider == "gemini":
            chain.append(GeminiProvider(model))
        elif provider == "openrouter":
            chain.append(OpenAICompatProvider("openrouter", OPENROUTER_URL, "OPENROUTER_API_KEY", model, mode,
                                              max_frames=max_frames))
        elif provider in OPTIONAL:
            url, key_env, key_fn = OPTIONAL[provider]
            p = OpenAICompatProvider(provider, url, key_env, model, mode, max_frames=max_frames, key_fn=key_fn)
            if p._key_fn():  # no key -> leave it out quietly
                chain.append(p)
        else:
            raise ValueError(f"unknown provider in ANALYZE_CHAIN: {provider!r}")
    if not chain:
        raise ValueError("ANALYZE_CHAIN is empty")
    return chain
