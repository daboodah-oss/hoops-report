#!/usr/bin/env python3
"""Collector: fetch the current season's three Torvik files and commit them to `raw-cache`.

Run from a clone of this repo on a network Torvik accepts (not GitHub Actions), with push
access to origin, shortly before the daily workflow (06:17 ET):

    python scripts/collect_torvik.py                  # current season, label "external"
    python scripts/collect_torvik.py --label vm --dry-run
    python scripts/collect_torvik.py --label vm --force   # ignore the 20 h cache (game night)

Downloads go through hoops.ingest.fetch: same 20 h cache, 3 s polite delay and identifying
user agent as the pipeline, one pull per file per day.  --force unlinks the three cached
Torvik files first, so the fetch is fresh even inside the cache window (the game-night
publisher needs tonight's box score, not this morning's snapshot).  The branch is written with git
plumbing (hash-object / mktree / commit-tree), so the clone's working tree and current
branch are untouched.  Each commit replaces the tree: the branch tip holds only the latest
files plus manifest.json.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hoops import config, ingest, rawcache  # noqa: E402


def git(*args, inp: bytes | None = None) -> str:
    r = subprocess.run(["git", "-C", str(config.ROOT), *args], input=inp,
                       capture_output=True, check=True)
    return r.stdout.decode().strip()


def push(remote: str, commit: str) -> None:
    """Push the raw-cache commit, retrying once. The push failed
    transiently in service (exit 128, Nov 29 and Dec 1, 2026) while the
    identical manual push succeeded moments later, and git()'s captured
    stderr never reached the log, so a failed attempt prints git's own
    error here before the retry and before giving up."""
    refspec = f"{commit}:refs/heads/{rawcache.BRANCH}"
    err = ""
    for attempt in (1, 2):
        r = subprocess.run(["git", "-C", str(config.ROOT), "push", "-q", remote, refspec],
                           capture_output=True)
        if r.returncode == 0:
            return
        err = r.stderr.decode(errors="replace").strip()
        print(f"push attempt {attempt} failed (exit {r.returncode}): {err}", file=sys.stderr)
    raise SystemExit(f"push to {remote}/{rawcache.BRANCH} failed after 2 attempts: {err}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", type=int, default=config.current_season())
    ap.add_argument("--label", default="external", help="collector name recorded in the manifest")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--dry-run", action="store_true", help="fetch and build the commit, do not push")
    ap.add_argument("--force", action="store_true",
                    help="bypass the 20 h fetch cache: unlink the cached Torvik files and re-download")
    a = ap.parse_args()

    if a.force:
        for name in rawcache.torvik_files(a.season):
            (config.RAW / name).unlink(missing_ok=True)

    paths = {name: ingest.fetch(url, name, refresh=True)
             for name, url in rawcache.torvik_files(a.season).items()}
    manifest = rawcache.build_manifest(a.season, paths, a.label)
    mbytes = (json.dumps(manifest, indent=2) + "\n").encode()

    entries = [(rawcache.MANIFEST, git("hash-object", "-w", "--stdin", inp=mbytes))]
    entries += [(n, git("hash-object", "-w", str(p))) for n, p in paths.items()]
    tree = git("mktree", inp="".join(f"100644 blob {sha}\t{n}\n" for n, sha in sorted(entries)).encode())

    parent = []
    try:
        git("fetch", "-q", "--depth=1", a.remote, rawcache.BRANCH)
        parent = ["-p", git("rev-parse", "FETCH_HEAD")]
    except subprocess.CalledProcessError:
        print(f"{rawcache.BRANCH} not on {a.remote} yet; creating it")
    msg = f"raw: torvik {a.season} collected {manifest['collected_utc']} ({a.label})"
    commit = git("-c", "user.name=hoops-report-collector", "-c", "user.email=collector@users.noreply.github.com",
                 "commit-tree", tree, *parent, "-m", msg)

    for n, f in manifest["files"].items():
        print(f"{n}: {f['bytes']} bytes, fetched {f['fetched_utc']}, sha256 {f['sha256'][:12]}")
    if a.dry_run:
        print(f"dry run: built {commit}, not pushed")
        return
    push(a.remote, commit)
    print(f"pushed {commit[:12]} to {a.remote}/{rawcache.BRANCH}")


if __name__ == "__main__":
    main()
