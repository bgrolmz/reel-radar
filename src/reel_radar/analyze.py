"""Reel analysis: local transcript + a chain of LLM providers -> validated ReelAnalysis."""
import json
from pathlib import Path

from .providers import ProviderError, build_chain, one_line
from .schema import ReelAnalysis

PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "analyze.md"


MAX_TRANSCRIPT_CHARS = 8000  # ~10 min of speech; a longer prompt makes free models hit the 180 s request limit


class AnalyzeError(RuntimeError):
    pass


def clip_transcript(text: str, limit: int = MAX_TRANSCRIPT_CHARS) -> str:
    """Cut at a word boundary and say so, so the model knows the rest of the speech is missing."""
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return f"{cut} … [transkript kısaltıldı: ilk {len(cut)} / {len(text)} karakter]"


def build_prompt(caption: str = "", profile: str = "", transcript: str | None = None, note: str = "") -> str:
    # Plain replace (not str.format): caption/transcript text may contain braces.
    if transcript is None:
        t = "(not available)"
    else:
        t = clip_transcript(transcript) or "(no speech detected)"
    schema = json.dumps(ReelAnalysis.model_json_schema(), ensure_ascii=False)
    return (
        PROMPT_PATH.read_text(encoding="utf-8")
        .replace("<<CAPTION>>", caption or "(none)")
        .replace("<<TRANSCRIPT>>", t)
        .replace("<<NOTE>>", note or "(none)")
        .replace("<<PROFILE>>", profile or "(none)")
        .replace("<<SCHEMA>>", schema)
    )


X_INTRO = ("ÖNEMLİ: Bu bir Instagram reeli değil, X (Twitter) kaydı; video yok. Aşağıdaki CAPTION alanı gönderinin "
           "metni, bağladığı makale/alıntı ve linklerdir. 'Reel' yerine 'gönderi' de; yalnızca bu metne dayan.\n\n")


def analyze_text(video_path, caption: str = "", profile: str = "", providers: list | None = None,
                 transcript: str | None = None, note: str = "") -> tuple[ReelAnalysis, str]:
    """Same output as analyze_video, from text only (X bookmarks). `video_path` is ignored (None)."""
    providers = providers if providers is not None else build_chain()
    prompt = X_INTRO + build_prompt(caption, profile, None, note)
    errors = []
    for p in providers:
        try:
            result = ReelAnalysis.model_validate_json(p.complete(prompt))
        except ProviderError as exc:
            errors.append(one_line(exc))
            continue
        except ValueError as exc:
            errors.append(f"{p.name}: output failed schema validation: {one_line(exc)[:200]}")
            continue
        result.transcript = None  # no speech in an X post; never keep a model-written "transcript"
        if "x" not in result.tags:
            result.tags.append("x")
        return result, p.name
    raise AnalyzeError("all providers failed:\n  " + "\n  ".join(errors))


def analyze_video(
    video_path: Path,
    caption: str = "",
    profile: str = "",
    providers: list | None = None,
    transcript: str | None = None,
    note: str = "",
) -> tuple[ReelAnalysis, str]:
    """Try providers in order; return (analysis, provider name). Any failure moves to the next one.

    `transcript` comes from our local Whisper run (None = not available). When present it
    overwrites whatever the LLM wrote, so the stored text is from code, not model memory.
    `note` is only the free-text part of the owner's note (# commands are handled by code).
    """
    providers = providers if providers is not None else build_chain()
    prompt = build_prompt(caption, profile, transcript, note)
    errors = []
    for p in providers:
        try:
            text = p.analyze(video_path, prompt)
            result = ReelAnalysis.model_validate_json(text)
        except ProviderError as exc:
            errors.append(one_line(exc))
            continue
        except ValueError as exc:  # pydantic ValidationError is a ValueError
            errors.append(f"{p.name}: output failed schema validation: {one_line(exc)[:200]}")
            continue
        result.transcript = transcript or None  # only our Whisper text is stored, never the LLM's
        return result, p.name
    raise AnalyzeError("all providers failed:\n  " + "\n  ".join(errors))
