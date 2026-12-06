@echo off
rem Reel Radar: one scheduled tick (Windows Task Scheduler runs this every 30 minutes).
rem  0) once a day: is the Instagram token still valid? (warning file data\TOKEN_UYARI.txt + Windows popup)
rem  1) pull reels Meta pushed to the webhook mailbox (share button)
rem  2) poll the inbox for pasted links
rem  3) analyse up to 6 queued reels (live ones first; stops quietly when the free quota is used up)
rem  3b) then up to 6 X bookmarks, 65 s apart (text only, Groq first: its free tier allows ~1 call/min; Instagram always goes first)
rem  4) give 2 older reels the deeper write-up (model's opinion, key points)
rem  5) look for deadlines in 2 older reels (only those whose text has date words)
rem  6) write new/refreshed reels to Notion (needs NOTION_TOKEN)
rem  7) popup for dates 7/1/0 days away (Notion Tarihler table; each reminder shown once)
rem RADAR_HOME = folder with .env, data\ and .venv ; RADAR_SRC = folder with the reel_radar package
set RADAR_HOME=%~dp0..
set RADAR_SRC=%RADAR_HOME%\src
set PYTHONPATH=%RADAR_SRC%
set PYTHONIOENCODING=utf-8
cd /d "%RADAR_HOME%"
echo ==== %date% %time% >> data\tick.log
.venv\Scripts\python.exe -m reel_radar.pipeline check-token >> data\tick.log 2>&1
.venv\Scripts\python.exe -m reel_radar.pipeline pull >> data\tick.log 2>&1
.venv\Scripts\python.exe -m reel_radar.pipeline poll >> data\tick.log 2>&1
.venv\Scripts\python.exe -m reel_radar.pipeline run --limit 6 >> data\tick.log 2>&1
.venv\Scripts\python.exe -m reel_radar.pipeline run --source x --limit 6 --pause 65 >> data\tick.log 2>&1
.venv\Scripts\python.exe -m reel_radar.pipeline deepen --limit 2 >> data\tick.log 2>&1
.venv\Scripts\python.exe -m reel_radar.pipeline dates --limit 2 >> data\tick.log 2>&1
.venv\Scripts\python.exe -m reel_radar.pipeline push >> data\tick.log 2>&1
.venv\Scripts\python.exe -m reel_radar.pipeline remind >> data\tick.log 2>&1
