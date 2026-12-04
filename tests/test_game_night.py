"""Game-night publisher decision logic: schedule parsing, window math, Torvik
detection, and the already-published gate.  Pure functions only; no network."""
import importlib.util
import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Indiana/Indianapolis")
ROOT = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location("game_night", ROOT / "scripts" / "game_night.py")
gn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gn)

SCHEDULE = json.loads((ROOT / "tests" / "fixtures" / "espn_schedule_sample.json").read_text())


def _row(date_s, team, opp):
    """A minimal Torvik team-game row: detection reads fields 0 (date), 2 (team), 4 (opponent)."""
    r = [None] * 31
    r[0], r[2], r[4], r[5], r[6] = date_s, team, opp, "H", "W, 80-70"
    return r


def test_parse_schedule_extracts_and_sorts():
    games = gn.parse_schedule(SCHEDULE)
    assert [g["event_id"] for g in games] == ["401900001", "401900002", "401900003"]
    g = games[0]
    assert g["date"] == "2026-12-02"                    # 2026-12-03T00:00Z is Dec 2 in ET
    assert g["tip"] == datetime(2026, 12, 2, 19, 0, tzinfo=ET)
    assert g["opponent"] == "Purdue Boilermakers"


def test_parse_schedule_opponent_when_indiana_is_away():
    games = gn.parse_schedule(SCHEDULE)
    ill = next(g for g in games if g["event_id"] == "401900003")
    assert ill["opponent"] == "Illinois Fighting Illini"
    assert ill["date"] == "2026-12-09"                  # 2026-12-10T01:30Z is Dec 9 in ET


def test_game_on():
    games = gn.parse_schedule(SCHEDULE)
    assert gn.game_on(games, date(2026, 12, 2))["event_id"] == "401900001"
    assert gn.game_on(games, date(2026, 12, 3)) is None


def test_window_math():
    tip = datetime(2026, 12, 2, 19, 0, tzinfo=ET)
    assert gn.poll_start(tip) == datetime(2026, 12, 2, 21, 5, tzinfo=ET)
    assert gn.cutoff_for(date(2026, 12, 2)) == datetime(2026, 12, 3, 2, 0, tzinfo=ET)


def test_next_check():
    tip = datetime(2026, 12, 7, 19, 0, tzinfo=ET)
    day = date(2026, 12, 7)
    # Before the window: the next check is the moment it opens (tip + 2:05).
    assert gn.next_check(datetime(2026, 12, 7, 11, 47, tzinfo=ET), tip, day) == \
        datetime(2026, 12, 7, 21, 5, tzinfo=ET)
    # Inside the window: one check interval (15 min) from now.
    assert gn.next_check(datetime(2026, 12, 7, 21, 20, tzinfo=ET), tip, day) == \
        datetime(2026, 12, 7, 21, 35, tzinfo=ET)
    # Too close to the 2:00 AM cutoff, and past it: no next check.
    assert gn.next_check(datetime(2026, 12, 8, 1, 50, tzinfo=ET), tip, day) is None
    assert gn.next_check(datetime(2026, 12, 8, 2, 30, tzinfo=ET), tip, day) is None


def test_detect_game():
    rows = [_row("12/2/26", "Duke", "Kansas"),
            _row("12/1/26", "Indiana", "Rutgers"),
            _row("12/2/26", "Rutgers", "Indiana")]
    assert gn.detect_game(rows, "Indiana", "2026-12-02")        # found as the opponent
    assert gn.detect_game(rows, "Indiana", "2026-12-01")        # found as the row's team
    assert not gn.detect_game(rows, "Indiana", "2026-12-03")    # no Indiana game that date
    assert not gn.detect_game([], "Indiana", "2026-12-02")


def test_detect_game_four_digit_year_and_junk_rows():
    rows = [["not a date", 0, "Indiana", "B1G", "Purdue"],
            _row("12/02/2026", "Indiana", "Purdue")]
    assert gn.detect_game(rows, "Indiana", "2026-12-02")


def test_already_published():
    assert gn.already_published({"last_game_date": "2026-12-02"}, "2026-12-02")
    assert gn.already_published({"last_game_date": "2026-12-03"}, "2026-12-02")
    assert not gn.already_published({"last_game_date": "2026-12-01"}, "2026-12-02")
    assert not gn.already_published({}, "2026-12-02")
    assert not gn.already_published(None, "2026-12-02")
