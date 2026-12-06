"""CLI: reel-radar <url> [--caption ...] [--note "#hediye deniz ..."] | --file video.mp4"""
import argparse
import sys
import tempfile
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

from .analyze import AnalyzeError, analyze_video
from .download import DownloadError, download_reel
from .notes import apply_note, parse_note
from .profile import load_sections, profile_for_extraction
from .providers import build_chain
from .transcribe import TranscribeError, transcribe


def _run(video: Path, caption: str, note: str, chain_spec: str | None, use_whisper: bool):
    cmds = parse_note(note)  # # commands handled here, by code
    profile = profile_for_extraction(load_sections(), cmds)
    transcript = None
    if use_whisper:
        try:
            transcript = transcribe(video)
        except TranscribeError as exc:  # not fatal: the LLM still sees frames and caption
            print(f"warning: {exc}", file=sys.stderr)
    result, used = analyze_video(video, caption, profile, build_chain(chain_spec), transcript, cmds.free_text)
    return apply_note(result, cmds), used


def main(argv: list[str] | None = None) -> int:
    load_dotenv(find_dotenv(usecwd=True))  # .env of the folder you run from, not of the code
    ap = argparse.ArgumentParser(prog="reel-radar", description="Analyze one Instagram Reel.")
    ap.add_argument("url", nargs="?", help="Reel URL")
    ap.add_argument("--file", type=Path, help="Analyze a local video instead of downloading")
    ap.add_argument("--caption", default="", help="Override caption text")
    ap.add_argument("--note", default="", help='Your note under the reel, e.g. "#hediye deniz çok tatlı"')
    ap.add_argument("--chain", default=None, help='Provider chain, e.g. "gemini|gemini-3.6-flash"')
    ap.add_argument("--no-whisper", action="store_true", help="Skip local speech-to-text")
    args = ap.parse_args(argv)

    if not args.url and not args.file:
        ap.error("give a reel URL or --file")

    use_whisper = not args.no_whisper
    try:
        if args.file:
            result, used = _run(args.file, args.caption, args.note, args.chain, use_whisper)
        else:
            with tempfile.TemporaryDirectory() as tmp:
                video, dl_caption = download_reel(args.url, Path(tmp))
                result, used = _run(video, args.caption or dl_caption, args.note, args.chain, use_whisper)
    except (DownloadError, AnalyzeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"provider: {used}", file=sys.stderr)
    print(result.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
