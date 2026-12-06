# Reel Radar

*Türkçe özet: Instagram'da arkadaşlarımla paylaştığım reelleri ve X'te kaydettiğim gönderileri ücretsiz
yapay zekâ modelleriyle analiz edip Notion'da düzenli bir bilgi bankasına çeviren kişisel bir veri hattı.*

Reel Radar turns the Instagram Reels my friends and I send each other, plus my X (Twitter) bookmarks, into a
searchable Notion knowledge base. Every item is transcribed, analyzed by an LLM, categorized, checked against
real data where possible and filed into the right list: watch list, tools & repos, ideas, gifts, places.

It runs unattended on a laptop every 30 minutes, entirely on **free tiers**, and processes around 200 items a
day (backlog: ~1,700 reels and ~250 bookmarks).

## How it works

```
Instagram DM / share button ─┐
X bookmarks (browser export) ─┼─► SQLite queue (priority lanes, retries, quota pause)
                              │
reel ─► yt-dlp download ─► faster-whisper transcript (local, no quota)
                        └► key frames (ffmpeg)
     ─► LLM provider chain ─► JSON validated against a Pydantic schema
          OpenRouter (NVIDIA Nemotron VL, Gemma) → Groq (text) → Gemini Flash
     ─► facts by code: GitHub API (stars, activity, license), Wikidata / TMDB / OMDb (films)
     ─► "deepen" pass: pros/cons, use cases, first steps; date extraction for reminders
     ─► Notion API: Archive · Watch list · Tools & repos · Ideas · shared lists
```

## Design choices worth noting

- **The LLM never produces numbers.** Ratings, stars, dates and scores come from APIs or are computed in code;
  the model only writes text. Its own "transcript" is discarded and replaced by the local Whisper output.
- **A chain of free providers instead of one paid API.** Each provider is tried in order; any error moves to the
  next. When *every* provider answers "rate limited" the run stops and pauses, so queued items do not burn retries.
  Limits were measured, not guessed (e.g. on Groq's free tier one model caps output at 1K tokens/min, so the text
  lane uses another model and spaces calls 65 s apart).
- **Schema first.** Every model answer must validate against `schema.py` (Pydantic); invalid output counts as a
  provider failure.
- **Privacy by design.** Only the profile sections relevant to an item's category are sent to the LLM; friends'
  notes are never sent to a model, they are written to Notion as-is. Commands in notes (`#hediye <person>`,
  `#izle`, `#dene` …) are parsed by code.
- **Fail fast, never hang.** Network timeouts on downloads and API calls; a stuck step must not block the
  scheduled run.

## Stack

Python 3.13 · yt-dlp · ffmpeg · faster-whisper · Pydantic · httpx · SQLite · Notion API ·
OpenRouter / Groq / Gemini · Cloudflare Worker (Instagram webhook) · Windows Task Scheduler · pytest (146 tests)

## Setup

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -e ".[dev]"
cp .env.example .env               # OPENROUTER_API_KEY (free); optional GEMINI_API_KEY, GROQ_API_KEY, NOTION_TOKEN
cp profile.example.md profile.md   # optional: personalizes "why is this useful for me"; git-ignored
```
Needs `ffmpeg` on PATH.

## Use

```bash
# one reel, printed as JSON
.venv/Scripts/python.exe -m reel_radar.cli "https://www.instagram.com/reel/XXXX/" --note "#hediye deniz"

# queue + batch
.venv/Scripts/python.exe -m reel_radar.pipeline add "https://www.instagram.com/reel/XXXX/" --note "#dene"
.venv/Scripts/python.exe -m reel_radar.pipeline run --limit 6               # Instagram lane
.venv/Scripts/python.exe -m reel_radar.pipeline ximport bookmarks.json     # X bookmarks
.venv/Scripts/python.exe -m reel_radar.pipeline run --source x --limit 6   # X lane (text only)
.venv/Scripts/python.exe -m reel_radar.pipeline push                       # write to Notion
.venv/Scripts/python.exe -m reel_radar.pipeline stats

.venv/Scripts/python.exe -m pytest -q
```

`scripts/radar_tick.cmd` is the scheduled job (every 30 min): pull new reels, analyze, deepen, find dates,
push to Notion, show reminders.

## Layout

```
src/reel_radar/   pipeline, providers (LLM chain), analyze, download, transcribe, frames, queue,
                  notion_api / notion_map, enrich_* (GitHub, films), x_source, dates, audience
prompts/          analysis prompt
tests/            pytest suite (no network: providers and APIs are faked)
webhook/          Cloudflare Worker that receives Instagram share events
tools/            browser helper to collect DM history
```
