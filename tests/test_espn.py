"""GameTracker extraction from a trimmed real ESPN summary (Indiana 90, Kentucky 76,
event 401916290).  No network:  ingest.espn_json is patched to return the fixture."""
import copy
import json
from pathlib import Path
from unittest import mock

from hoops import espn

FIX = Path(__file__).resolve().parent / "fixtures"
SUMMARY = json.loads((FIX / "espn_summary_401916290_trimmed.json").read_text())
EXPECTED_SCORING = (FIX / "espn_scoring_plays_401916290_expected.json").read_text()
IU, UK = "84", "96"


def _run(summary=SUMMARY):
    with mock.patch.object(espn.ingest, "espn_json", return_value=summary):
        return espn.scoring_progression("401916290")


def _fg_plays(summary=SUMMARY):
    return [p for p in summary["plays"] if p.get("shootingPlay") and p.get("pointsAttempted") in (2, 3)]


def test_free_throws_excluded_including_missed():
    fts = [p for p in SUMMARY["plays"] if p.get("pointsAttempted") == 1]
    missed = [p for p in fts if not p.get("scoringPlay")]
    assert missed and all(p["type"]["text"] == "MadeFreeThrow" for p in missed)  # ESPN mislabels misses
    attempts = espn.field_goal_attempts(SUMMARY["plays"])
    assert len(attempts) == len(_fg_plays())
    assert len(attempts) == 61 + 63                         # no free throw slipped in


def test_made_follows_scoring_play_and_three_follows_points_attempted():
    plays = _fg_plays()
    attempts = espn.field_goal_attempts(plays)              # fixture plays are already in t order
    assert [a["made"] for a in attempts] == [bool(p["scoringPlay"]) for p in plays]
    assert [a["three"] for a in attempts] == [p["pointsAttempted"] == 3 for p in plays]
    assert any(a["three"] and not a["made"] for a in attempts)
    assert any(not a["three"] and a["made"] for a in attempts)


def test_t_matches_clock_seconds_on_known_plays():
    plays = _fg_plays()
    attempts = espn.field_goal_attempts(plays)
    for p, a in zip(plays, attempts):
        assert a["t"] == espn.clock_seconds(p["period"]["number"], p["clock"]["displayValue"])
        assert a["team_id"] == p["team"]["id"] and isinstance(a["team_id"], str)
    half = [a for a in attempts if a["t"] == 1200.0]        # the 0:00 end-of-half heave
    assert half == [{"t": 1200.0, "team_id": IU, "made": False, "three": True}]


def test_attempts_sorted_by_t_and_stable_within_a_second():
    out = _run()["attempts"]
    assert [a["t"] for a in out] == sorted(a["t"] for a in out)
    shuffled = [{"period": {"number": 1}, "clock": {"displayValue": c}, "team": {"id": tid},
                 "shootingPlay": True, "pointsAttempted": 2, "scoringPlay": made}
                for c, tid, made in [("10:00", "A", True), ("15:00", "B", False), ("10:00", "B", False)]]
    got = espn.field_goal_attempts(shuffled)
    assert [(a["t"], a["team_id"]) for a in got] == [(300.0, "B"), (600.0, "A"), (600.0, "B")]


def test_boxscore_check_on_fixture():
    box = espn.boxscore_fg(SUMMARY)
    assert box == {UK: (33, 61), IU: (25, 62)}
    res = _run()
    att = res["attempts"]
    derived = {tid: (sum(a["made"] for a in att if a["team_id"] == tid),
                     sum(a["team_id"] == tid for a in att)) for tid in (IU, UK)}
    assert derived == {UK: (33, 61), IU: (25, 63)}          # the known Indiana +1 FGA
    assert res["verified"]["fg_matches_boxscore"] is False

    fixed = copy.deepcopy(SUMMARY)                          # box agreeing with the plays -> True
    for t in fixed["boxscore"]["teams"]:
        if t["team"]["id"] == IU:
            for s in t["statistics"]:
                if s["name"] == "fieldGoalsMade-fieldGoalsAttempted":
                    s["displayValue"] = "25-63"
    assert _run(fixed)["verified"]["fg_matches_boxscore"] is True

    missing = copy.deepcopy(SUMMARY)                        # no box score -> cannot verify
    del missing["boxscore"]
    assert _run(missing)["verified"]["fg_matches_boxscore"] is False


def test_scoring_plays_byte_identical_to_previous_code():
    res = _run()
    assert json.dumps(res["scoring_plays"], separators=(",", ":")) + "\n" == EXPECTED_SCORING
    assert res["verified"]["final_score_matches"] and res["verified"]["monotonic"]
    assert list(res) == ["event_id", "date", "teams", "neutral", "periods", "scoring_plays", "attempts", "verified"]
