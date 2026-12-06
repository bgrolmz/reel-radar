import json
from types import SimpleNamespace

import pytest

from reel_radar.analyze import AnalyzeError, analyze_video, build_prompt
from reel_radar.providers import (
    GeminiProvider,
    OpenAICompatProvider,
    ProviderError,
    _strip_code_fence,
    build_chain,
)
from reel_radar.schema import Category

GOOD = json.dumps({"category": "film_series", "title": "T", "summary": "S",
                   "items": [{"kind": "film", "name": "Inception", "year": 2010}],
                   "transcript": "llm heard this"})


class FakeProvider:
    def __init__(self, name, text=None, exc=None):
        self.name, self.text, self.exc, self.calls = name, text, exc, 0

    def analyze(self, video_path, prompt):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.text


# --- prompt ---

def test_prompt_fills_all_placeholders_and_keeps_braces():
    p = build_prompt("cap {x}", "student", "hello world")
    assert "cap {x}" in p and "student" in p and "hello world" in p
    assert '"category"' in p  # JSON schema is embedded
    assert "<<" not in p


def test_prompt_marks_missing_and_empty_transcript():
    assert "(not available)" in build_prompt(transcript=None)
    assert "(no speech detected)" in build_prompt(transcript="")


# --- chain logic ---

def test_first_provider_success(tmp_path):
    a = FakeProvider("a", GOOD)
    r, used = analyze_video(tmp_path / "v.mp4", providers=[a, FakeProvider("b", GOOD)])
    assert used == "a" and r.category is Category.film_series


def test_falls_through_on_provider_error_and_bad_json(tmp_path):
    a = FakeProvider("a", exc=ProviderError("a HTTP 503"))
    b = FakeProvider("b", '{"category":"nope"}')
    c = FakeProvider("c", GOOD)
    r, used = analyze_video(tmp_path / "v.mp4", providers=[a, b, c])
    assert used == "c" and a.calls == b.calls == c.calls == 1


def test_all_fail_lists_every_error(tmp_path):
    with pytest.raises(AnalyzeError) as ei:
        analyze_video(tmp_path / "v.mp4", providers=[FakeProvider("a", exc=ProviderError("boom-a")),
                                                     FakeProvider("b", "not json")])
    assert "boom-a" in str(ei.value) and "b:" in str(ei.value)


def test_local_transcript_overrides_llm_transcript(tmp_path):
    r, _ = analyze_video(tmp_path / "v.mp4", providers=[FakeProvider("a", GOOD)], transcript="from whisper")
    assert r.transcript == "from whisper"
    r, _ = analyze_video(tmp_path / "v.mp4", providers=[FakeProvider("a", GOOD)], transcript=None)
    assert r.transcript is None  # never store the LLM's own "transcript"


def test_build_chain_parses_model_ids_with_colons():
    chain = build_chain("openrouter|qwen/qwen3.8-27b:free|video, openrouter|n/vl:free, gemini|gemini-3.6-flash")
    assert [p.name for p in chain] == ["openrouter|qwen/qwen3.8-27b:free|video",
                                       "openrouter|n/vl:free|frames", "gemini|gemini-3.6-flash"]
    with pytest.raises(ValueError):
        build_chain("nope|x")


def test_strip_code_fence():
    assert _strip_code_fence('```json\n{"a":1}\n```') == '{"a":1}'
    assert _strip_code_fence('{"a":1}') == '{"a":1}'


# --- OpenAI-compatible provider (OpenRouter) ---

class FakeHttp:
    def __init__(self, status=200, payload=None, text=""):
        self.status, self.payload, self.text, self.sent = status, payload, text, None

    def post(self, url, headers, json, timeout):
        self.sent = SimpleNamespace(url=url, headers=headers, json=json, timeout=timeout)
        return SimpleNamespace(status_code=self.status, json=lambda: self.payload, text=self.text)


def _video(tmp_path):
    v = tmp_path / "v.mp4"
    v.write_bytes(b"\x00\x01fakevideo")
    return v


def test_openrouter_frames_mode_sends_images(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    http = FakeHttp(payload={"choices": [{"message": {"content": GOOD}}]})
    p = OpenAICompatProvider("openrouter", "https://x", "OPENROUTER_API_KEY", "m", "frames",
                             http=http, frame_grabber=lambda v: [b"img1", b"img2"])
    p.analyze(_video(tmp_path), "P")
    parts = http.sent.json["messages"][0]["content"]
    assert [x["type"] for x in parts] == ["text", "image_url", "image_url"]
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_openrouter_frame_failure_is_provider_error(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")

    def boom(v):
        raise RuntimeError("no ffmpeg")

    p = OpenAICompatProvider("openrouter", "https://x", "OPENROUTER_API_KEY", "m", "frames",
                             http=FakeHttp(), frame_grabber=boom)
    with pytest.raises(ProviderError, match="frame extraction"):
        p.analyze(_video(tmp_path), "P")


def test_openrouter_sends_video_and_parses_reply(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    http = FakeHttp(payload={"choices": [{"message": {"content": "```json\n" + GOOD + "\n```"}}]})
    p = OpenAICompatProvider("openrouter", "https://x/api/v1/", "OPENROUTER_API_KEY", "m:free", "video", http=http)
    assert json.loads(p.analyze(_video(tmp_path), "PROMPT"))["title"] == "T"
    assert http.sent.url == "https://x/api/v1/chat/completions"
    parts = http.sent.json["messages"][0]["content"]
    assert parts[0] == {"type": "text", "text": "PROMPT"}
    assert parts[1]["video_url"]["url"].startswith("data:video/mp4;base64,")


@pytest.mark.parametrize("http", [
    FakeHttp(status=429, text="rate limited"),
    FakeHttp(payload={"error": {"code": 502, "message": "upstream"}}),
    FakeHttp(payload={"weird": True}),
])
def test_openrouter_errors_become_provider_errors(tmp_path, monkeypatch, http):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    p = OpenAICompatProvider("openrouter", "https://x", "OPENROUTER_API_KEY", "m", "video", http=http)
    with pytest.raises(ProviderError):
        p.analyze(_video(tmp_path), "P")


def test_openrouter_missing_key(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    p = OpenAICompatProvider("openrouter", "https://x", "OPENROUTER_API_KEY", "m", http=FakeHttp())
    with pytest.raises(ProviderError, match="not set"):
        p.analyze(_video(tmp_path), "P")


# --- Gemini provider ---

class FakeFiles:
    def __init__(self, state="ACTIVE"):
        self.state, self.deleted = state, []

    def upload(self, file):
        return SimpleNamespace(name="files/1", state=SimpleNamespace(name=self.state))

    def get(self, name):
        return SimpleNamespace(name=name, state=SimpleNamespace(name="ACTIVE"))

    def delete(self, name):
        self.deleted.append(name)


def _gemini_client(text=GOOD, state="ACTIVE", exc=None):
    def gen(**kw):
        if exc:
            raise exc
        return SimpleNamespace(text=text)
    return SimpleNamespace(files=FakeFiles(state), models=SimpleNamespace(generate_content=gen))


def test_gemini_ok_and_cleans_up(tmp_path):
    c = _gemini_client()
    assert GeminiProvider("m", client=c).analyze(tmp_path / "v.mp4", "P") == GOOD
    assert c.files.deleted == ["files/1"]


def test_gemini_api_error_becomes_provider_error(tmp_path):
    from google.genai import errors
    err = errors.APIError(503, {"error": {"code": 503, "message": "busy", "status": "UNAVAILABLE"}})
    c = _gemini_client(exc=err)
    with pytest.raises(ProviderError, match="503"):
        GeminiProvider("m", client=c).analyze(tmp_path / "v.mp4", "P")
    assert c.files.deleted == ["files/1"]


def test_gemini_timeout_becomes_provider_error(tmp_path):
    c = _gemini_client(exc=TimeoutError("The read operation timed out"))
    with pytest.raises(ProviderError, match="timed out"):
        GeminiProvider("m", client=c).analyze(tmp_path / "v.mp4", "P")
    with pytest.raises(ProviderError, match="timed out"):
        GeminiProvider("m", client=c).complete("P")
    assert c.files.deleted == ["files/1"]



def test_gemini_upload_timeout_becomes_provider_error(tmp_path):
    c = _gemini_client()

    def bad_upload(file):
        raise TimeoutError("upload timed out")
    c.files.upload = bad_upload
    with pytest.raises(ProviderError, match="upload failed"):
        GeminiProvider("m", client=c).analyze(tmp_path / "v.mp4", "P")

@pytest.mark.parametrize("client", [_gemini_client(text=""), _gemini_client(state="FAILED")])
def test_gemini_empty_or_failed_file(tmp_path, client):
    with pytest.raises(ProviderError):
        GeminiProvider("m", client=client).analyze(tmp_path / "v.mp4", "P")


def test_schema_tolerates_nulls_old_names_and_unknown_values():
    from reel_radar.schema import ItemKind, ReelAnalysis, UserList
    r = ReelAnalysis.model_validate_json(json.dumps({
        "category": "coding_tool", "title": "T", "summary": "S", "confidence": 0.5,
        "tags": None, "items": [{"kind": "gadget", "name": "X"}], "claims": None,
        "lists": ["hediye", "uydurma", "hediye"]}))
    assert r.category is Category.tech_tool            # v1 name mapped
    assert r.tags == r.claims == []                     # null -> []
    assert r.items[0].kind is ItemKind.other            # unknown kind -> other
    assert r.lists == [UserList.gift]                   # unknown dropped, duplicates removed
    assert not hasattr(r, "confidence")                 # LLM scores are not part of the schema


def test_prompt_contains_note_and_no_score_rule():
    p = build_prompt(note="bunu sonra dene")
    assert "bunu sonra dene" in p and "Do NOT output any score" in p


def test_optional_provider_joins_only_with_a_key(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert [p.name for p in build_chain("groq|q|frames:2, gemini|g")] == ["gemini|g"]
    monkeypatch.setenv("GROQ_API_KEY", "k")
    chain = build_chain("groq|qwen/qwen3.8-27b|frames:2")
    assert chain[0].name == "groq|qwen/qwen3.8-27b|frames" and chain[0].max_frames == 2
    assert chain[0].base_url == "https://api.groq.com/openai/v1"


def test_max_frames_is_passed_to_the_grabber(tmp_path):
    asked = []
    http = FakeHttp(payload={"choices": [{"message": {"content": GOOD}}]})
    p = OpenAICompatProvider("groq", "https://x", "GROQ_API_KEY", "m", "frames", http=http,
                             frame_grabber=lambda v, n: asked.append(n) or [b"a"] * n, max_frames=3,
                             key_fn=lambda: "t")
    p.analyze(_video(tmp_path), "P")
    assert asked == [3] and len(http.sent.json["messages"][0]["content"]) == 4
    assert http.sent.headers["Authorization"] == "Bearer t"
