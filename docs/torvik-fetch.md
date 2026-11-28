# Torvik fetch on GitHub Actions: collector + raw-cache design

Status: built 2026-11-28 in answer to `docs/torvik-fetch-fix-brief.md`.  Fetch layer only; the engine, parser, gates and data layout are unchanged.

## Why

Torvik returns 403 to GitHub Actions egress IPs.  The same URLs return 200 from other networks with our own user agent.  So the Torvik pull happens off Actions, once a day, under our own identity, and the workflow consumes the result.

## How it works

1. **Collector** (`scripts/collect_torvik.py`) runs on a network Torvik accepts, from a clone of this repo with push access.  It downloads the current season's three files through `hoops.ingest.fetch` (20 h cache, 3 s polite delay, `config.USER_AGENT`), writes `manifest.json` (season, URL, fetch time, bytes, sha256 per file) and commits files + manifest to the **`raw-cache`** branch with git plumbing (the clone's working tree is untouched).  The branch tip holds only the latest files.
2. **Seed step** (`scripts/seed_raw_cache.py`, workflow step before the pipeline) fetches `raw-cache`, verifies every sha256, writes the files into `data/raw/` and sets each file's mtime to its real fetch time.  Checksum mismatch fails the build.  Missing branch or wrong season: notice, no seeding.
3. **Pipeline** runs unchanged.  `ingest.fetch` applies its normal rule: a copy younger than `CACHE_MAX_AGE_H` (20 h) is used; an older one triggers a direct fetch, which fails loudly while the block holds.  So stale data is never published silently.
4. **Freshness proof:** `data/<season>/meta.json` now carries `inputs`: per Torvik file, `fetched_utc`, `sha256`, and `via` (`collector` or `direct`).

Where files live: `raw-cache` branch (tip only matters).  `data/raw/` stays gitignored.

Byte-identity: verified 2026-11-28.  A direct-fetch run and a seeded run (with any Torvik request from the pipeline turned into a hard failure) produced identical `ratings.csv`, `games.csv`, `team_games.csv`, `players.csv`, `validation.json` and gametracker index; `meta.json` differed only in `built_utc` and `inputs.*.via`.

Gates unchanged: pytest (including the box-order regression test) runs first in the job, `parse.check_box_order` still refuses a build, and the validation band still exits 1 on the validation season.

## Commit step

`.github/scripts/commit_data.sh`, route `auto` (default): try a direct push to the run's branch; if refused (ruleset requires a PR, or the branch moved), push `data/run-<date>-<run id>`, open a PR with the `GITHUB_TOKEN` and merge it (or enable auto-merge if checks or reviews are required).  The log says which route was taken.  `workflow_dispatch` input `commit_route: pr` forces the PR route.

## Running it cold

Collector host (Budzilla's VM today; Jeff's NAS is the alternative), daily before the 06:17 ET workflow:

```bash
git clone https://github.com/daboodah-oss/hoops-report && cd hoops-report
pip install -r requirements.txt
# crontab (host in ET): pull latest code, then collect
47 5 * * * cd ~/hoops-report && git pull -q --ff-only && python3 scripts/collect_torvik.py --label vm >> ~/collect_torvik.log 2>&1
```

Manual run on Actions: dispatch `daily-pipeline`.  Manual full local run (no Actions): `python scripts/run_pipeline.py` from any accepted network, as before.

If the collector misses a day, the scheduled run fails at the Torvik fetch (stale copy, direct fetch 403).  Run the collector, then dispatch the workflow.
