# GameTracker running FG%:  pipeline spec

## What this builds

Each stored GameTracker file (`data/<season>/gametracker/<event_id>.json`)
gains one new field, `attempts`:  every field-goal attempt in the game, in
order, with its game-clock time, team, and whether it went in.  That is the
one ingredient the page needs to plot a running field-goal percentage for
each team, and it is the only thing this build adds.  The page work is a
separate follow-up (Budzilla's lane) and is not part of this build.

## Source data (already flowing through the pipeline)

`hoops/espn.py` `scoring_progression()` already downloads the ESPN summary
for each stored game (`ingest.espn_json`, cached).  The same response
carries the full play-by-play under `plays` (414 plays for the Kentucky
game, against 82 scoring plays) and the official box score under
`boxscore`.  No new network calls are needed.

Verified against the Kentucky summary (event 401916290, Indiana 90,
Kentucky 76):

- Field-goal attempts derived from `plays` (rule below):  Kentucky 33-61,
  Indiana 25-63.
- The response's own box score (`boxscore.teams[].statistics`, the
  `fieldGoalsMade-fieldGoalsAttempted` entry):  Kentucky 33-61,
  Indiana 25-62.
- Made shots match for both teams.  Indiana attempts are one higher from
  the plays than from the box score.  See "The one known discrepancy."

## Extraction rules

From the same `plays` array `scoring_progression()` already reads:

1. An attempt is a play with `shootingPlay` true and `pointsAttempted`
   equal to 2 or 3.
2. Free throws are excluded by that rule:  they carry `pointsAttempted` 1.
   Do not key off `type.text` instead.  ESPN labels missed free throws
   `MadeFreeThrow` too (type id 540 covers both), so the type text cannot
   separate anything.
3. `made` is the play's `scoringPlay` flag.  Do not use `scoreValue`:
   a missed free throw carries `scoreValue` 1, and the flag is the only
   reliable make/miss signal.
4. `t` uses the existing `clock_seconds(period, clock.displayValue)`
   helper, the same convention as `scoring_plays`, so attempts and
   scoring plays share one axis.
5. `team_id` is `play.team.id`, a string, matching `teams.home.id` /
   `teams.away.id` in the same file.
6. Order:  sort by `t`, stable, preserving the feed's order inside a
   second (the feed order is the play order; running totals at a given
   second are read after the last attempt at that second).

## Output contract

Add to each game file, beside `scoring_plays`:

```json
"attempts": [{"t": 28.0, "team_id": "84", "made": true, "three": false}]
```

- `t`:  float, elapsed game seconds.
- `team_id`:  string.
- `made`:  bool.
- `three`:  bool, true when `pointsAttempted` is 3.  FG% does not need
  it; it is stored now so a future running 3P% view needs no second
  pipeline change or backfill.

Add to the existing `verified` object:

```json
"fg_matches_boxscore": true
```

True when, for both teams, the attempts-derived FGM and FGA totals equal
the box score's `fieldGoalsMade-fieldGoalsAttempted` for that game.  The
index builder in `scripts/run_pipeline.py` already spreads `verified`
into `gametracker/index.json`, so the flag reaches the index with no
index-format change.  Do not add this flag to the `bad`/unverified list
that `run_pipeline.py` computes from `final_score_matches` and
`monotonic` until the discrepancy below is resolved; log it with the
game's line instead.

Nothing else changes:  `scoring_plays`, the file layout, and the index
shape stay exactly as they are.

## The one known discrepancy

Kentucky game:  plays give Indiana 63 attempts, the box score says 62;
makes agree (25), and Kentucky agrees on both (33-61).  Part of this
build is finding the cause in the play data.  Candidates worth checking
first:  an attempt logged at exactly 0:00 of a period (the Kentucky feed
has one at the end of the first half), and an attempt waved off by a foul
or violation that the feed still flags as a shooting play.

Done looks like one of these:

- A corrected extraction rule that makes FGA match the box score on
  every stored game, with the rule stated in a code comment; or
- A written explanation in the PR of which play class causes the
  difference and why it cannot be separated reliably, with
  `fg_matches_boxscore` left false for the affected games.

Either way, report the per-game FGM/FGA comparison (plays vs box score,
both teams) in the PR for all stored games.

## Backfill

None needed as a separate step.  `run_pipeline.py` calls
`scoring_progression()` for every completed Indiana game on every run,
and the summaries are cached, so the next ordinary run rewrites all
stored game files with `attempts` included.  The game-night job reaches
the same code path, so game-night publishes carry attempts too.  Confirm
in the PR that all currently stored games (9) gained `attempts` and the
new verified flag after one run.

## Tests

There is no `tests/test_espn.py` yet; add one, following the existing
fixture style under `tests/fixtures/`:

- A trimmed real summary fixture (the Kentucky game is a good source)
  asserting:  free throws are excluded, including a missed free throw;
  `made` follows `scoringPlay`; `t` matches `clock_seconds` on known
  plays; attempts come out sorted by `t`; the `three` flag follows
  `pointsAttempted`.
- A box-score check on the fixture:  derived totals compared against the
  fixture's `boxscore`, with the verified flag set accordingly.
- A regression asserting `scoring_plays` output for the fixture is
  byte-identical to what the current code produces.

The full existing suite must stay green.

## Acceptance

- [ ] Every stored game file contains `attempts` and
      `verified.fg_matches_boxscore` after one pipeline run.
- [ ] FGM from attempts equals the box score for both teams in every
      stored game.
- [ ] FGA matches too, or the discrepancy is explained per the section
      above and the flag says so.
- [ ] `scoring_plays` and the index format are unchanged apart from the
      mirrored flag.
- [ ] New tests pass; the existing suite passes.

## Non-goals

- No page changes (the FG% view is a later, separate piece).
- No change to how non-stored games resolve live; the page already
  downloads this same summary for those.
- No new data sources, no new network calls, no schema changes beyond
  the two additions above.
