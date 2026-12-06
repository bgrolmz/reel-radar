"""Batch pipeline over the SQLite queue.

    python -m reel_radar.pipeline add <url> [--note ...] [--sender ...] [--sent-at ...]
    python -m reel_radar.pipeline import links.jsonl      # {"url","note","sender","sent_at"} per line
    python -m reel_radar.pipeline run --limit 20          # download -> whisper -> LLM -> GitHub facts
    python -m reel_radar.pipeline push                    # done rows -> Notion (needs NOTION_TOKEN)
    python -m reel_radar.pipeline export out.jsonl        # done rows as Notion-ready JSON
    python -m reel_radar.pipeline stats
"""
import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

from . import queue as q
from .analyze import AnalyzeError, analyze_video
from .download import DownloadError, download_reel
from .enrich_film import enrich_title
from .enrich_github import enrich_repo
from .enrich_tmdb import enrich_tmdb
from .notes import apply_note, parse_note
from .notion_map import GENERIC_TOOLS, WATCH_KINDS, all_rows
from .profile import load_sections, profile_for_extraction
from .providers import build_chain
from .audience import SHARED, audiences, display_name
from .schema import Category, ItemKind, ReelAnalysis
from .transcribe import TranscribeError, transcribe

GITHUB_CATEGORIES = {Category.tech_tool, Category.finance, Category.content_creation, Category.learning}


def _log(msg: str):
    print(msg, file=sys.stderr, flush=True)


KB_VERSION = 2  # Faz 2.5: use_cases / requirements / first_try / maker + looked-up links
# Apps, models and sites are often open source too; their GitHub page is looked up by exact name, but a hit
# only counts if it is popular enough that a same-named toy repo is unlikely (see enrich_github.find_repo).
LOOKUP_KINDS = (ItemKind.repo, ItemKind.app, ItemKind.ai_model, ItemKind.website)


def github_facts(r: ReelAnalysis, enrich=enrich_repo, skip=()) -> dict:
    """Look up tool items on GitHub (code facts, no LLM). Max 6 per reel to respect rate limits."""
    if r.category not in GITHUB_CATEGORIES:
        return {}
    out = {}
    tools = [i for i in r.items if i.kind in LOOKUP_KINDS and i.name.strip().lower() not in GENERIC_TOOLS
             and i.name not in skip]  # skip: names already looked up (saves the small search quota)
    for it in tools[:6]:
        out[it.name] = enrich(it.name, it.url, strict=it.kind is not ItemKind.repo)
    return out


def best_film_facts(name: str, year: int | None) -> dict:
    """TMDB (+OMDb ratings) when TMDB_API_KEY is set, else Wikidata."""
    return enrich_tmdb(name, year) or enrich_title(name, year)


def film_facts(r: ReelAnalysis, enrich=best_film_facts) -> dict:
    """Facts for each film/series item (max 4 per reel)."""
    films = [it for it in r.items if it.kind in WATCH_KINDS][:4]
    return {it.name: enrich(it.name, it.year) for it in films}


QUOTA_PAUSE_S = 3 * 3600  # after an all-429 answer, wait before downloading/transcribing again


# 429 = daily/rate limit, 503 = model overloaded: not the reel's fault. Only the status code the provider
# reported counts ("HTTP 429", "Gemini API error 503"), not a 429 that happens to be in a response body.
# Download failed because our own connection is down (3 Dec 2026: 6 reels failed right after wake-up).
OFFLINE = re.compile(r"getaddrinfo failed|Failed to resolve|Connection aborted|WinError 10054|10051|"
                     r"Read timed out|Network is unreachable", re.IGNORECASE)


def is_online(host: str = "www.instagram.com") -> bool:
    """A connection error alone may be this one reel (Instagram reset it). Only when Instagram cannot be
    reached at all is our own connection down; then the run stops and the reel keeps its attempt."""
    import socket
    try:
        socket.create_connection((host, 443), timeout=5).close()
        return True
    except OSError:
        return False


# Groq answers its per-minute token limit with 413 "Request too large ... tokens per minute": a limit, not a bad item.
TRANSIENT = re.compile(r"\b(?:HTTP|error) (?:429|503)\b|\bHTTP 413\b.*per minute")


def quota_exhausted(error: str) -> bool:
    """True when every provider in the chain answered 429 or 503 (limit or overload).

    One entry per provider, each starting with two spaces. A provider's own message may run over several
    lines (Gemini adds '* Quota exceeded ...'), so the entries are split on the newline+indent, not on
    every newline (2 Dec 2026: a continuation line counted as a non-429 provider and burned attempts)."""
    entries = [e for e in error.split("\n  ")[1:] if e.strip()]
    return bool(entries) and all(TRANSIENT.search(e) for e in entries)


def sender_label(sender: str | None) -> str:
    """'deniz:deniz_x' -> 'deniz'. Rows without a label (manual add, old export) belong to the owner."""
    sender = sender or ""
    return sender.split(":", 1)[0].lower() if ":" in sender else "ben"


def long_video_note(video, duration=None) -> str:
    """For videos longer than MAX_VIDEO_S: tell the model what it gets, so it does not invent the rest."""
    from .frames import FrameError, video_duration
    from .providers import MAX_VIDEO_S
    from .transcribe import MAX_SPEECH_S

    if video is None and duration is None:
        return ""  # X bookmarks: text only
    try:
        d = video_duration(video) if duration is None else duration
    except FrameError:
        return ""  # unknown length (or a test stand-in): no note
    if d <= MAX_VIDEO_S:
        return ""
    speech = "tamamı" if d <= MAX_SPEECH_S else f"yalnızca ilk {MAX_SPEECH_S // 60} dakikası"
    return (f"[Uzun video: {d / 60:.1f} dk. Kareler videonun tamamına yayılmış; konuşmanın {speech} yazıya "
            f"döküldü; video olarak bakılırsa yalnızca ilk {MAX_VIDEO_S // 60} dakika gösterilir. "
            "Görmediğin kısmı tahmin etme.]\n")


def process_one(con, row, chain=None, sections=None, analyze=analyze_video, download=download_reel,
                stt=transcribe, enrich=enrich_repo, enrich_film=best_film_facts) -> str:
    """Returns 'done' | 'failed' | 'skipped'. Never raises for a single bad reel."""
    code = row["shortcode"]
    label = sender_label(row["sender"])
    # only the owner's own notes are parsed and sent to the LLM; other people's text stays out of it
    cmds = parse_note(row["note"] if label == "ben" else "")
    profile = profile_for_extraction(sections if sections is not None else load_sections(), cmds)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            video, caption = download(row["url"], Path(tmp))
            caption = caption or (row["caption"] if "caption" in row.keys() else "") or ""
            caption = long_video_note(video) + caption
            try:
                transcript = stt(video)
            except TranscribeError as exc:
                _log(f"  whisper failed ({exc}); continuing without transcript")
                transcript = None
            result, provider = analyze(video, caption, profile, chain if chain is not None else build_chain(),
                                       transcript, cmds.free_text)
    except DownloadError as exc:
        msg = str(exc)
        if OFFLINE.search(msg) and not is_online():
            return "offline"  # our connection dropped (laptop just woke up): not the reel's fault, no attempt used
        photo ="No video formats" in msg or "/p/" in row["url"] and "video" in msg.lower()
        q.mark_failed(con, code, msg, skip=photo)
        return "skipped" if photo else "failed"
    except AnalyzeError as exc:
        if quota_exhausted(str(exc)):
            return "quota"  # daily free limit, not the reel's fault: keep it pending, no attempt used
        q.mark_failed(con, code, str(exc))
        return "failed"
    apply_note(result, cmds)
    # a model that skipped use_cases leaves the reel one step behind, so `deepen` fills it in once
    complete = result.use_cases is not None or result.category is Category.humor_other
    result.kb_version = KB_VERSION if complete else KB_VERSION - 1
    if SHARED in audiences(label, row["note"] or "") and "birlikte" not in result.tags:
        result.tags.append("birlikte")
    facts = {"github": github_facts(result, enrich), "film": film_facts(result, enrich_film),
             "dates_checked": True}  # the analysis already looked for deadlines
    q.mark_done(con, code, provider, result.model_dump(mode="json"), facts)
    return "done"


def research_one(con, row, chain=None, sections=None, review=None) -> str:
    """Claim check for reels whose repos were found on GitHub. Stores result in enrich_json['research']."""
    from .research import review_repos
    review = review or review_repos
    r = ReelAnalysis.model_validate_json(row["result_json"])
    enrich = json.loads(row["enrich_json"] or "{}")
    if not any(v.get("found") for v in (enrich.get("github") or {}).values()):
        enrich["research"] = {"skipped": "no repo found on GitHub"}
        status = "skipped"
    else:
        profile = profile_for_extraction(sections if sections is not None else load_sections(), parse_note(""))
        try:
            repos, used = review(r.claims, enrich["github"], profile, chain)
            enrich["research"] = {"repos": repos, "provider": used}
            status = "done"
        except Exception as exc:  # ProviderError etc.: leave unresearched, retry next run
            _log(f"  research failed: {str(exc)[:200]}")
            return "failed"
    con.execute("UPDATE reels SET enrich_json=?, notion_page=NULL WHERE shortcode=?",
                (json.dumps(enrich, ensure_ascii=False), row["shortcode"]))
    con.commit()
    return status


def push_now(con, code: str, client=None) -> str | None:
    """Write one freshly analysed reel to Notion right away (3 Dec 2026), so it does not wait for the end of
    the tick. Any error only logs: the reel keeps notion_page NULL and the tick's `push` step retries it."""
    try:
        if client is None:
            if not os.environ.get("NOTION_TOKEN"):
                return None
            from .notion_api import NotionClient
            client = NotionClient()
        row = con.execute("SELECT * FROM reels WHERE shortcode=?", (code,)).fetchone()
        page = client.write_reel(rows_for_notion(row), refresh=True)
        q.set_notion_page(con, code, page)
        _log(f"  {code} -> Notion {page}")
        return page
    except Exception as exc:  # noqa: BLE001 - Notion trouble must not stop the analysis run
        _log(f"  {code}: Notion write failed, `push` will retry ({str(exc)[:200]})")
        return None


def rows_for_notion(row) -> dict:
    r = ReelAnalysis.model_validate_json(row["result_json"])
    enrich = json.loads(row["enrich_json"] or "{}")
    label = sender_label(row["sender"])
    note = row["note"] or ""
    return all_rows(r, row["url"], row["shortcode"], enrich.get("github"), enrich.get("film"),
                    (enrich.get("research") or {}).get("repos"),
                    audience=audiences(label, note),
                    sender_note="" if label == "ben" else note,  # the owner's note is already "Benim notum"
                    recommender=display_name(label),
                    sender=row["sender"] or "", sent_at=row["sent_at"] or "",
                    times_sent=row["times_sent"] or 1, provider=row["provider"] or "",
                    caption=row["caption"] or "")


def main(argv=None) -> int:
    load_dotenv(find_dotenv(usecwd=True))  # .env of the folder you run from, not of the code
    ap = argparse.ArgumentParser(prog="reel_radar.pipeline")
    ap.add_argument("--db", type=Path, default=q.DEFAULT_DB)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add"); a.add_argument("url"); a.add_argument("--note", default="")
    a.add_argument("--sender", default=""); a.add_argument("--sent-at", default="")
    i = sub.add_parser("import"); i.add_argument("file", type=Path)
    r = sub.add_parser("run"); r.add_argument("--limit", type=int, default=20)
    r.add_argument("--pause", type=float, default=3.0, help="seconds between reels")
    r.add_argument("--source", choices=["ig", "x"], default="ig", help="ig = Instagram reels, x = X bookmarks")
    xi = sub.add_parser("ximport", help="queue X bookmarks read by Claude in Chrome (JSON files)")
    xi.add_argument("files", type=Path, nargs="+")
    rs = sub.add_parser("research"); rs.add_argument("--limit", type=int, default=10)
    rs.add_argument("--redo", action="store_true", help="also re-check reels already researched")
    de = sub.add_parser("deepen", help="add the deeper write-up (opinion, key points) to older reels")
    de.add_argument("--limit", type=int, default=3)
    da = sub.add_parser("dates", help="look for deadlines in reels analysed before dates existed")
    da.add_argument("--limit", type=int, default=3, help="max model requests this run")
    sub.add_parser("remind", help="popup for dates 7/1/0 days away (Notion Tarihler table)")
    sub.add_parser("films", help="refresh film facts for processed reels (after adding TMDB/OMDb keys)")
    ps = sub.add_parser("push"); ps.add_argument("--limit", type=int, default=0, help="0 = all")
    e = sub.add_parser("export"); e.add_argument("file", type=Path)
    sub.add_parser("stats")
    po = sub.add_parser("poll", help="queue new reels from the radar account's DMs (Instagram Graph API)")
    po.add_argument("--run", type=int, default=0, help="then process up to N queued reels")
    pu = sub.add_parser("pull", help="queue reels pushed by Meta to the webhook mailbox (share button)")
    pu.add_argument("--run", type=int, default=0, help="then process up to N queued reels")
    ct = sub.add_parser("check-token", help="once a day: is the Instagram token still valid? (warns if not)")
    ct.add_argument("--force", action="store_true", help="check even if already checked today")
    args = ap.parse_args(argv)
    con = q.connect(args.db)

    if args.cmd == "add":
        print("added" if q.add(con, args.url, args.note, args.sender, args.sent_at) else "already queued (count +1)")
    elif args.cmd == "import":
        new = dup = 0
        for line in args.file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                d = json.loads(line)
                if q.add(con, d["url"], d.get("note", ""), d.get("sender", ""), d.get("sent_at", "")):
                    new += 1
                else:
                    dup += 1
        print(f"imported {new} new, {dup} repeats")
    elif args.cmd == "ximport":
        from .x_source import import_files
        new, dup = import_files(con, args.files)
        print(f"x imported {new} new, {dup} repeats")
    elif args.cmd == "run":
        marker = Path(args.db).parent / ".quota_hit"
        if marker.exists() and time.time() - marker.stat().st_mtime < QUOTA_PAUSE_S:
            _log("free quota was used up recently; skipping analysis this time (reels stay queued)")
            print(json.dumps(q.stats(con)))
            return 0
        sections = load_sections()
        if args.source == "x":
            from .analyze import analyze_text
            from .deepen import DEFAULT_DEEPEN_CHAIN
            chain = build_chain(os.getenv("DEEPEN_CHAIN", DEFAULT_DEEPEN_CHAIN))  # text models
            opts = {"analyze": analyze_text, "download": lambda url, d: (None, ""), "stt": lambda v: None}
        else:
            chain, opts = build_chain(), {}
        batch = q.next_batch(con, args.limit, args.source)
        _log(f"processing {len(batch)} {'X bookmarks' if args.source == 'x' else 'reels'}")
        for n, row in enumerate(batch, 1):
            t = time.monotonic()
            status = process_one(con, row, chain, sections, **opts)
            _log(f"[{n}/{len(batch)}] {row['shortcode']}: {status} ({time.monotonic() - t:.0f}s)")
            if status == "done":
                push_now(con, row["shortcode"])
            if status == "quota":
                _log("free model quota used up for today; stopping, the rest stays pending")
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
                break
            if status == "offline":
                _log("no internet connection; stopping, the rest stays pending")
                break
            time.sleep(args.pause)
        print(json.dumps(q.stats(con)))
    elif args.cmd == "research":
        rows = [r for r in con.execute("SELECT * FROM reels WHERE status='done'").fetchall()
                if args.redo and (json.loads(r["enrich_json"] or "{}").get("research") or {}).get("repos")
                or "research" not in json.loads(r["enrich_json"] or "{}")][: args.limit]
        sections = load_sections()
        for row in rows:
            _log(f"{row['shortcode']}: research {research_one(con, row, sections=sections)}")
        print(f"researched {len(rows)}")
    elif args.cmd == "deepen":
        from .deepen import deepen
        from .providers import ProviderError
        marker = Path(args.db).parent / ".quota_hit"
        if marker.exists() and time.time() - marker.stat().st_mtime < QUOTA_PAUSE_S:
            _log("free quota was used up recently; skipping deepen")
            return 0
        sections = load_sections()
        todo = [r for r in con.execute("SELECT * FROM reels WHERE status='done' ORDER BY "
                                       "CASE WHEN sender LIKE '%:%' THEN 0 ELSE 1 END, sent_at DESC").fetchall()
                if ReelAnalysis.model_validate_json(r["result_json"]).kb_version < KB_VERSION][: args.limit]
        n = 0
        for row in todo:
            r = ReelAnalysis.model_validate_json(row["result_json"])
            label = sender_label(row["sender"])
            profile = profile_for_extraction(sections, parse_note(row["note"] if label == "ben" else ""))
            try:
                new, provider = deepen(r, profile)
            except ProviderError as exc:
                if quota_exhausted(str(exc)):
                    marker.parent.mkdir(parents=True, exist_ok=True)
                    marker.touch()
                    _log("free model quota used up; deepen stops, the rest waits")
                    break
                _log(f"{row['shortcode']}: deepen failed ({str(exc)[:200]})")
                continue
            new.kb_version = KB_VERSION
            enrich = json.loads(row["enrich_json"] or "{}")
            enrich["github"] = {**(enrich.get("github") or {}), **github_facts(
                new, skip={k for k, v in (enrich.get("github") or {}).items() if not v.get("error")})}  # links for apps/models too
            con.execute("UPDATE reels SET result_json=?, enrich_json=?, notion_page=NULL WHERE shortcode=?",
                        (json.dumps(new.model_dump(mode="json"), ensure_ascii=False),
                         json.dumps(enrich, ensure_ascii=False), row["shortcode"]))
            con.commit()
            n += 1
            _log(f"{row['shortcode']}: deepened ({provider})")
        print(f"deepened {n}")
    elif args.cmd == "dates":
        from .dates import extract, has_hint
        from .deepen import DEFAULT_DEEPEN_CHAIN
        from .providers import ProviderError
        marker = Path(args.db).parent / ".quota_hit"
        chain = build_chain(os.getenv("DEEPEN_CHAIN", DEFAULT_DEEPEN_CHAIN))
        asked = found = 0
        for row in con.execute("SELECT * FROM reels WHERE status='done'").fetchall():
            enrich = json.loads(row["enrich_json"] or "{}")
            if enrich.get("dates_checked"):
                continue
            r = ReelAnalysis.model_validate_json(row["result_json"])
            if has_hint(r, row["caption"] or ""):  # no date-like words -> no request needed
                if asked >= args.limit or (marker.exists() and time.time() - marker.stat().st_mtime < QUOTA_PAUSE_S):
                    continue
                asked += 1
                try:
                    r.deadlines, provider = extract(r, row["caption"] or "", chain)
                except ProviderError as exc:
                    if quota_exhausted(str(exc)):
                        marker.parent.mkdir(parents=True, exist_ok=True)
                        marker.touch()
                    _log(f"{row['shortcode']}: dates failed ({str(exc)[:200]})")
                    continue
                _log(f"{row['shortcode']}: {len(r.deadlines)} date(s) ({provider})")
            enrich["dates_checked"] = True
            refresh = ", notion_page=NULL" if r.deadlines else ""  # push writes the new Tarihler rows
            con.execute(f"UPDATE reels SET result_json=?, enrich_json=?{refresh} WHERE shortcode=?",
                        (json.dumps(r.model_dump(mode="json"), ensure_ascii=False),
                         json.dumps(enrich, ensure_ascii=False), row["shortcode"]))
            con.commit()
            found += len(r.deadlines)
        print(f"dates: asked {asked}, found {found}")
    elif args.cmd == "remind":
        from .dates import notion_enabled, remind
        if not notion_enabled():
            print("NOTION_DS_TARIHLER is not set; no reminders")
            return 0
        from .notion_api import NotionClient
        lines = remind(NotionClient().dates_between, Path(args.db).parent)
        print("\n".join(lines) or "nothing due")
    elif args.cmd == "films":
        n = 0
        for row in con.execute("SELECT * FROM reels WHERE status='done'").fetchall():
            r = ReelAnalysis.model_validate_json(row["result_json"])
            facts = film_facts(r)
            if facts:
                enrich = json.loads(row["enrich_json"] or "{}")
                enrich["film"] = facts
                con.execute("UPDATE reels SET enrich_json=?, notion_page=NULL WHERE shortcode=?",
                            (json.dumps(enrich, ensure_ascii=False), row["shortcode"]))
                con.commit()
                n += 1
                _log(f"{row['shortcode']}: " + ", ".join(f"{k}={'ok' if v.get('found') else 'yok'}" for k, v in facts.items()))
        print(f"refreshed {n}")
    elif args.cmd == "push":
        from .notion_api import NotionClient
        client = NotionClient()
        rows = con.execute("SELECT * FROM reels WHERE status='done' AND notion_page IS NULL "
                           "ORDER BY CASE WHEN sender LIKE '%:%' THEN 0 ELSE 1 END, sent_at DESC").fetchall()
        rows = rows[: args.limit] if args.limit else rows
        for row in rows:
            # notion_page is cleared by `films`/`deepen`: then existing pages are rewritten, not skipped
            page = client.write_reel(rows_for_notion(row), refresh=True)
            q.set_notion_page(con, row["shortcode"], page)
            _log(f"{row['shortcode']} -> {page}")
        print(f"pushed {len(rows)}")
    elif args.cmd == "export":
        rows = con.execute("SELECT * FROM reels WHERE status='done'").fetchall()
        with args.file.open("w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps({"code": row["shortcode"], "notion_page": row["notion_page"],
                                    **rows_for_notion(row)}, ensure_ascii=False) + "\n")
        print(f"exported {len(rows)}")
    elif args.cmd == "pull":
        from .ig_inbox import GraphClient, parse_senders
        from .ig_webhook import Mailbox, pull
        senders = parse_senders(os.environ.get("RADAR_SENDERS", ""))
        stats = pull(con, Mailbox(os.environ.get("WEBHOOK_URL", ""), os.environ.get("WEBHOOK_PULL_TOKEN", "")),
                     GraphClient(os.environ.get("INSTAGRAM_TOKEN", "").strip()), senders,
                     own_id=os.environ.get("IG_USER_ID", "").strip(),
                     media_dir=Path(args.db).parent / "media")
        print(json.dumps(stats))
        if args.run:
            return main(["--db", str(args.db), "run", "--limit", str(args.run)])
    elif args.cmd == "poll":
        from .ig_inbox import GraphClient, parse_senders, poll
        senders = parse_senders(os.environ.get("RADAR_SENDERS", ""))
        if not senders:
            print("RADAR_SENDERS is empty in .env (e.g. owner.account=ben,second.account=ben) - nothing would be queued")
            return 1
        stats = poll(con, GraphClient(os.environ.get("INSTAGRAM_TOKEN", "").strip()),
                     os.environ.get("IG_USER_ID", "").strip(), senders)
        print(json.dumps(stats))
        if args.run:
            return main(["--db", str(args.db), "run", "--limit", str(args.run)])
    elif args.cmd == "check-token":
        from .token_check import daily
        res = daily(Path(args.db).parent, os.environ.get("INSTAGRAM_TOKEN", "").strip(),
                    os.environ.get("META_APP_SECRET", "").strip(), force=args.force)
        print(json.dumps(res, ensure_ascii=False))
        return 1 if res["status"] == "broken" else 0
    elif args.cmd == "stats":
        print(json.dumps(q.stats(con)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
