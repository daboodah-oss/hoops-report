#!/usr/bin/env python3
"""Game-night publisher: put tonight's Indiana game on the site the night it is played.

The daily path (collector 05:47 ET, VM pipeline 05:52 ET) leaves a game played in the
evening off hoops.daboodah.com until the next morning.  This script closes that gap on
Indiana game nights only:

    python scripts/game_night.py

Each run is a single short check; no run waits or polls in a loop (a scheduled run
that sits for hours gets killed by the platform, which is how the first version
died on 2026-12-03).  Flow: read Indiana's ESPN schedule (team id in config).  No
game today (ET): print one line and exit 0.  Game today and the live site already
shows it: exit 0.  Before the poll window (tip + 2 h 05 min), or inside it with
Torvik not yet posting the game: print a NEXT_CHECK line naming when the next
check should run and exit 0; the cron worker chains a one-off run for that time,
so checks land every 15 minutes inside the window without any run staying alive.
Cutoff 2:00 AM ET: exit 0 without publishing; the 05:52 ET VM run remains the
backstop.  On detection: refresh the cached ESPN schedule (so the pipeline's
GameTracker step sees the game as completed), collect with --force (fresh Torvik
files, cache bypassed), publish through scripts/run_pipeline_vm.sh (the same path
as the 05:52 ET run), then verify the live meta.json shows today's date.  Any
failure exits nonzero.

Started daily at 11:47 ET by the Muse cron `hoops-game-night`, whose worker
follows the NEXT_CHECK contract; see docs/torvik-fetch.md.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402

from hoops import config, ingest  # noqa: E402
from hoops.parse import _date as _torvik_date  # noqa: E402  (parse Torvik dates exactly as parse.py does)

ET = ZoneInfo("America/Indiana/Indianapolis")
TEAM_ID = config.ESPN_CENTER_TEAM_ID
TEAM_NAME = config.CENTER_TEAM
GAME_LEN = timedelta(hours=2, minutes=5)     # earliest a tipped game can plausibly be final
CHECK_INTERVAL = timedelta(minutes=15)       # cadence of chained checks inside the poll window
META_URL = "https://hoops.daboodah.com/data/{season}/meta.json"


# ---------- pure decision logic (unit-tested in tests/test_game_night.py) ----------

def parse_schedule(d: dict, team_id: int = TEAM_ID) -> list[dict]:
    """ESPN schedule JSON -> [{event_id, date, tip, opponent, name}], sorted by tip.

    `tip` is an aware datetime in ET; `date` is its ET calendar date (ESPN stamps are
    UTC, and an evening ET tip is already the next day in UTC).  The opponent is the
    competitor that is not team_id."""
    games = []
    for e in d.get("events", []):
        tip = datetime.fromisoformat(e["date"].replace("Z", "+00:00")).astimezone(ET)
        opponent = ""
        comps = (e.get("competitions") or [{}])[0].get("competitors", [])
        for c in comps:
            team = c.get("team", {})
            if str(team.get("id")) != str(team_id):
                opponent = team.get("displayName", "")
        games.append({"event_id": e["id"], "date": tip.date().isoformat(), "tip": tip,
                      "opponent": opponent, "name": e.get("name", "")})
    return sorted(games, key=lambda g: g["tip"])


def game_on(games: list[dict], day: date) -> dict | None:
    """The game whose ET date is `day`, or None."""
    iso = day.isoformat()
    for g in games:
        if g["date"] == iso:
            return g
    return None


def poll_start(tip: datetime) -> datetime:
    """First moment worth asking Torvik for the finished game."""
    return tip + GAME_LEN


def cutoff_for(day: date) -> datetime:
    """Give up at 2:00 AM ET the next morning; the daily run is the backstop."""
    return datetime.combine(day + timedelta(days=1), dtime(2, 0), tzinfo=ET)


def next_check(now: datetime, tip: datetime, day: date) -> datetime | None:
    """When the next single check should run, or None when the night is over.

    Before the poll window, the next check is the moment it opens; inside the
    window it is one CHECK_INTERVAL from now; a next check at or past the
    2:00 AM cutoff is no check at all (the daily run is the backstop)."""
    start, cutoff = poll_start(tip), cutoff_for(day)
    if now >= cutoff:
        return None
    if now < start:
        return start
    nxt = now + CHECK_INTERVAL
    return nxt if nxt < cutoff else None


def detect_game(rows: list, team: str, day_iso: str) -> bool:
    """True if Torvik gamestats rows hold a `team` game dated day_iso.

    Rows are team-games (each game appears twice): field 0 is the date in Torvik's
    M/D/YY format, field 2 the row's team, field 4 its opponent."""
    for r in rows:
        try:
            if _torvik_date(r[0]) != day_iso:
                continue
        except (ValueError, IndexError, TypeError):
            continue
        if r[2] == team or r[4] == team:
            return True
    return False


def already_published(meta: dict | None, day_iso: str) -> bool:
    """True if the live site's newest game is today or later (ISO dates sort as strings)."""
    if not meta:
        return False
    return (meta.get("last_game_date") or "") >= day_iso


# ---------- network and subprocess helpers ----------

def _get_json(url: str) -> dict:
    r = requests.get(url, headers={"User-Agent": config.USER_AGENT}, timeout=60)
    r.raise_for_status()
    return r.json()


def live_meta(season: int) -> dict | None:
    """The site's published meta.json, or None if it cannot be read right now."""
    try:
        return _get_json(META_URL.format(season=season) + f"?v={int(time.time())}")
    except requests.RequestException:
        return None


def fresh_schedule(season: int) -> dict:
    """Indiana's ESPN schedule, fetched fresh (the cached copy is unlinked first, so a
    moved tip time is never read stale; ingest.fetch then applies its polite delay)."""
    name = f"espn_{season}_schedule_{TEAM_ID}.json"
    config.RAW.mkdir(parents=True, exist_ok=True)
    (config.RAW / name).unlink(missing_ok=True)
    return ingest.espn_json(config.ESPN_SCHEDULE.format(team_id=TEAM_ID, year=season), name)


def torvik_rows(season: int) -> list:
    """One direct polite fetch of Torvik's gamestats file (ingest._get is the pipeline's
    own fetch: polite delay, identifying user agent, retries)."""
    return json.loads(ingest._get(config.TORVIK_GAMESTATS.format(year=season)))


def _env() -> dict:
    env = dict(os.environ)
    if "GIT_SSH_COMMAND" not in env:
        cfg = Path.home() / ".ssh" / "config"
        if cfg.exists():
            env["GIT_SSH_COMMAND"] = f"ssh -F {cfg}"
    return env


def _run(cmd: list[str]) -> None:
    print("game-night: $ " + " ".join(cmd), flush=True)
    r = subprocess.run(cmd, cwd=config.ROOT, env=_env())
    if r.returncode != 0:
        raise SystemExit(f"game-night: FAILED: {' '.join(cmd)} exited {r.returncode}")


def wait_for_live(season: int, day_iso: str, tries: int = 10, delay_s: int = 30) -> bool:
    """After publishing, Pages can take a minute to serve the new meta.json."""
    for _ in range(tries):
        meta = live_meta(season)
        if meta and meta.get("last_game_date") == day_iso:
            return True
        time.sleep(delay_s)
    return False


# ---------- main flow ----------

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", type=int, default=None, help="Torvik season year (default: current)")
    a = ap.parse_args()

    today = datetime.now(ET).date()
    season = a.season or config.current_season(today)
    day_iso = today.isoformat()

    game = game_on(parse_schedule(fresh_schedule(season)), today)
    if game is None:
        print(f"game-night: no {TEAM_NAME} game on {day_iso}; nothing to do")
        return 0
    print(f"game-night: {TEAM_NAME} vs {game['opponent']} today, tip "
          f"{game['tip']:%I:%M %p} ET (event {game['event_id']})", flush=True)

    if already_published(live_meta(season), day_iso):
        print("game-night: the live site already has today's game; nothing to do")
        return 0

    now = datetime.now(ET)
    start, cutoff = poll_start(game["tip"]), cutoff_for(today)
    if now >= cutoff:
        print(f"game-night: cutoff {cutoff:%I:%M %p} ET reached and the game is still "
              "not published; not publishing (the 05:52 ET VM run is the backstop)")
        return 0
    if now < start:
        print(f"game-night: NEXT_CHECK {start:%Y-%m-%dT%H:%M:%S}")
        print(f"game-night: the poll window opens at {start:%I:%M %p} ET "
              "(tip + 2 h 05 min); nothing to do yet")
        return 0
    if not detect_game(torvik_rows(season), TEAM_NAME, day_iso):
        nxt = next_check(now, game["tip"], today)
        if nxt is not None:
            print(f"game-night: NEXT_CHECK {nxt:%Y-%m-%dT%H:%M:%S}")
        print(f"game-night: Torvik has not posted the game yet "
              f"({now:%I:%M %p} ET); a later check will look again")
        return 0

    if already_published(live_meta(season), day_iso):
        print("game-night: the live site was updated since the last check; nothing to do")
        return 0

    print("game-night: Torvik has the game; collecting fresh and publishing", flush=True)
    # Refresh the cached schedule so the pipeline's GameTracker step reads the
    # game as completed: a copy cached before the final buzzer hides it (that
    # is what kept the 2026-12-03 game's GameTracker off the site).
    fresh_schedule(season)
    _run([sys.executable, "scripts/collect_torvik.py", "--label", "vm", "--force"])
    _run(["bash", "scripts/run_pipeline_vm.sh"])
    if not wait_for_live(season, day_iso):
        print(f"game-night: FAILED: live meta.json does not show last_game_date {day_iso} "
              "after publishing", file=sys.stderr)
        return 1
    print(f"game-night: published; the live site now includes {day_iso}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except requests.RequestException as e:
        print(f"game-night: FAILED: network error: {e}", file=sys.stderr)
        sys.exit(1)
