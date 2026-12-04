# Torvik fetch on GitHub Actions: collector + raw-cache design

Status: built 2026-11-28 in answer to `docs/torvik-fetch-fix-brief.md`.  Fetch layer only; the engine, parser, gates and data layout are unchanged.  Extended 2026-12-01:  the daily pipeline also runs on the collector VM (see "VM runner" below), and a failed re-fetch now falls back to the cached copy with a warning instead of failing the run.

## Why

Torvik returns 403 to GitHub Actions egress IPs.  The same URLs return 200 from other networks with our own user agent.  So the Torvik pull happens off Actions, once a day, under our own identity, and the workflow consumes the result.

## How it works

1. **Collector** (`scripts/collect_torvik.py`) runs on a network Torvik accepts, from a clone of this repo with push access.  It downloads the current season's three files through `hoops.ingest.fetch` (20 h cache, 3 s polite delay, `config.USER_AGENT`), writes `manifest.json` (season, URL, fetch time, bytes, sha256 per file) and commits files + manifest to the **`raw-cache`** branch with git plumbing (the clone's working tree is untouched).  The branch tip holds only the latest files.
2. **Seed step** (`scripts/seed_raw_cache.py`, workflow step before the pipeline) fetches `raw-cache`, verifies every sha256, writes the files into `data/raw/` and sets each file's mtime to its real fetch time.  Checksum mismatch fails the build.  Missing branch or wrong season: notice, no seeding.
3. **Pipeline** runs unchanged.  `ingest.fetch` applies its normal rule: a copy younger than `CACHE_MAX_AGE_H` (20 h) is used; an older one triggers a direct fetch.  If the direct fetch fails (the Actions block, or any network failure), the stale copy is used with a printed warning instead of failing the run: a day-old build beats no build, the data gates still apply, and the copy's real fetch time is recorded in the published provenance (point 4), so staleness is never silent even though the build proceeds.
4. **Freshness proof:** `data/<season>/meta.json` now carries `inputs`: per Torvik file, `fetched_utc`, `sha256`, and `via` (`collector` or `direct`).

Where files live: `raw-cache` branch (tip only matters).  `data/raw/` stays gitignored.

Byte-identity: verified 2026-11-28.  A direct-fetch run and a seeded run (with any Torvik request from the pipeline turned into a hard failure) produced identical `ratings.csv`, `games.csv`, `team_games.csv`, `players.csv`, `validation.json` and gametracker index; `meta.json` differed only in `built_utc` and `inputs.*.via`.

Gates unchanged: pytest (including the box-order regression test) runs first in the job, `parse.check_box_order` still refuses a build, and the validation band still exits 1 on the validation season.

## Commit step

`.github/scripts/commit_data.sh`, route `auto` (default): try a direct push to the run's branch; if refused (ruleset requires a PR, or the branch moved), push `data/run-<date>-<run id>`, open a PR with the `GITHUB_TOKEN` and merge it (or enable auto-merge if checks or reviews are required).  The log says which route was taken.  `workflow_dispatch` input `commit_route: pr` forces the PR route.

Verified 2026-11-28 on the dev branch (not yet on `main`):

- Run 46140458662 (`auto`, dev branch): seeded from `raw-cache`, all three inputs `via: collector`, pipeline and ESPN fetches succeeded, direct push accepted.  Committed `ratings.csv`, `games.csv`, `team_games.csv`, `players.csv` and the gametracker index were byte-identical to a local run over the same Torvik bytes.  `validation.json` differed only in the 16th digit of `pearson_adjem` (unpinned numpy/scipy versions, not the fetch layer).
- Run 46140587698 (`pr`, dev branch): data branch pushed, then `gh pr create` refused: **"GitHub Actions is not permitted to create or approve pull requests."**  The PR route needs the repo setting Settings > Actions > General > Workflow permissions > "Allow GitHub Actions to create and approve pull requests".  If the `main` ruleset also requires approvals or status checks, the bot PR waits on auto-merge (PRs opened by `GITHUB_TOKEN` do not trigger the `tests` workflow), so the ruleset should require 0 approvals and no status checks, or list GitHub Actions as a bypass actor (then the direct push simply succeeds).
- Direct push to `main` under the Tier 1 ruleset is still unproven: it can only be tested by a run on `main` after merge.  With `auto`, the first such run logs either "direct push to main accepted" or "refused; using the PR route".

## VM runner (added 2026-12-01)

Why:  GitHub's scheduler is the weak link.  On 2026-11-29 the scheduled run fired about 8 hours late and on 2026-11-30 later still; both times the seed had passed the 20 h freshness limit, the fallback direct fetch hit the Torvik block, and hoops.daboodah.com stayed a day behind until a manual dispatch.  The collector VM is already awake and holding a fresh seed at 05:47 ET, so the pipeline now runs there too instead of depending on Actions timing.

`scripts/run_pipeline_vm.sh` mirrors the workflow step for step in the collector's clone:  fast-forward main, drop leftover build output, `pytest`, seed from `raw-cache`, `run_pipeline.py`, then publish.  Publishing is `scripts/publish_data_vm.py`, a port of `commit_data.sh` to this VM:  same bot identity, same commit message, same auto route (direct push to main, else a `data/run-<date>-vm-<time>` branch plus a PR that it opens, merges and deletes).  The differences are transport only:  git pushes retry (the VM's egress proxy resets SSH connections), and the PR calls go through the GitHub API via the gh.py connector CLI (override its path with `HOOPS_GH_PY`).

Schedule on the VM (host in ET):  collector 05:47, runner ~05:52.  The Actions schedule (06:17 ET) stays enabled as a fallback.  Interaction:  an Actions run that starts after the VM publish reads the new main, builds from the same seed, produces identical data, and its commit step reports "no data changes".  The only overlap hazard is an Actions run building from a pre-publish checkout while a VM data PR merges underneath it, which can fail that run's commit step; it cannot corrupt data, and the next run heals it.  Recommendation on file (2026-12-01):  keep the Actions schedule through a soak of about two weeks of clean VM runs, then decide whether to disable it.

## Game-night publisher (added 2026-12-02)

Why:  the daily path publishes in the morning, so an evening Indiana game reaches the site hours after it ends.  Jeff asked for the IU data as soon as reasonably possible after a game; Torvik's posting of the box score is the only real wait, so the job keys off that.

`scripts/game_night.py` runs on the collector VM.  Each run is a single short check; no run waits or polls in a loop.  (The first version waited inside one run from 11:47 ET until after the game, and the platform killed it about 77 minutes in on 2026-12-03, hours before tip; scheduled runs cannot stay alive for hours.)  The daily Muse cron `hoops-game-night` (owned by the college-basketball-analysis-site goal) starts the chain at 11:47 ET, and its worker follows the script's NEXT_CHECK contract: when a run prints a `NEXT_CHECK <datetime>` line, the worker creates a one-off run for that time carrying the same instructions, so checks land every 15 minutes inside the poll window while every individual run lives for seconds to minutes.  Flow of one check:

1. Fetch Indiana's ESPN schedule fresh (team id 84; the cached copy is unlinked first, so a moved tip time is never read stale).  No Indiana game today (ET): print one line, exit 0.
2. If the live site's `meta.json` already shows today's date as `last_game_date` (a manual dispatch or an early publish beat it), exit 0.
3. Before the poll window (tip + 2 h 05 min): print NEXT_CHECK for the moment the window opens, exit 0.
4. Inside the window: one Torvik gamestats fetch with the pipeline's own polite fetch (`ingest._get`: 3 s delay, identifying user agent, retries).  No Indiana game dated today yet: print NEXT_CHECK for 15 minutes later, exit 0.
5. **Cutoff 2:00 AM ET:** exit 0 without publishing and chain no further check.  The 05:52 ET VM run remains the backstop, so a game Torvik posts late still lands in the morning.
6. On detection: refresh the cached ESPN schedule first (so the pipeline's GameTracker step reads the game as completed; a copy cached before the final buzzer hides the finished game from `completed_events`, which is what kept the 2026-12-03 game's GameTracker off the site), run the collector with `--force` (the three cached Torvik files are unlinked first, bypassing the 20 h cache, so the seed is tonight's data rather than the morning snapshot), then `scripts/run_pipeline_vm.sh` — the same publish path as the 05:52 ET run — then verify the live `meta.json` shows today's date, allowing a few minutes for Pages to serve it.

Failure behavior:  any failed step (collector, pipeline, live verification, network) exits nonzero with the failing step named; the cron then messages Jeff in the IU Basketball chat with the failing step and the last log lines (`~/game_night.log`) and the chain stops.  Exit 0 is always silent, whether the run published, found the game already published, hit the cutoff, chained a NEXT_CHECK, or no-opped on a non-game day.

Why the pipeline cannot serve a stale cache after a forced collect:  the forced collector writes the fresh files into `data/raw/` itself and commits the same bytes to `raw-cache` with the manifest's `fetched_utc` set to the forced fetch time (minutes old).  The runner's seed step installs those bytes with that fetch time as mtime (a local copy is only kept when it is already newer, and nothing local is newer than a fetch that just happened), and `ingest.fetch` then reads a copy minutes old, far inside the 20 h freshness window.  Verified in the PR that added this section.

Run it by hand any time:  `.venv/bin/python scripts/game_night.py` from the clone.  It always exits in seconds unless it is publishing (a few minutes); follow its NEXT_CHECK line by hand if you want the next look.

## Running it cold

Collector host (Budzilla's VM today; Jeff's NAS is the alternative), daily before the 06:17 ET workflow:

```bash
git clone https://github.com/daboodah-oss/hoops-report && cd hoops-report
pip install -r requirements.txt
# crontab (host in ET): pull latest code, then collect, then run the pipeline on the VM
47 5 * * * cd ~/hoops-report && git pull -q --ff-only && python3 scripts/collect_torvik.py --label vm >> ~/collect_torvik.log 2>&1
52 5 * * * cd ~/hoops-report && scripts/run_pipeline_vm.sh >> ~/run_pipeline_vm.log 2>&1
```

(On Budzilla's VM these are Muse cron jobs, `hoops-torvik-collector` and `hoops-pipeline-vm-runner`, owned by the college-basketball-analysis-site goal; the shell commands above are exactly what they run.)

Manual run on Actions: dispatch `daily-pipeline`.  Manual full local run (no Actions): `python scripts/run_pipeline.py` from any accepted network, as before.  Manual VM run with publish: `scripts/run_pipeline_vm.sh`.

If the collector misses a day, the VM runner and the Actions run both proceed on the stale seed with a warning (see point 3 above):  the site shows day-old data whose provenance says so, rather than staying behind silently.  Run the collector, then re-run either path to refresh.
