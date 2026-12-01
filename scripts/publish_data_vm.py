#!/usr/bin/env python3
"""Publish data/ from a pipeline run on this VM, mirroring .github/scripts/commit_data.sh.

    python scripts/publish_data_vm.py

Same publish shape as the Actions workflow:  commit data/ as hoops-report-bot with the
message "data: daily update <UTC date>", try a direct push to main, and if the push is
refused (the Tier 1 ruleset requires a PR), push data/run-<date>-vm-<time>, open a PR,
merge it and delete the branch.  The only difference is the transport:  git pushes go
over the clone's SSH remote (with retries, because the VM's egress proxy drops
connections), and the PR calls go through the GitHub API via the gh.py connector CLI
this VM uses for GitHub.  Set HOOPS_GH_PY to override its location.

Exit code 0 means the data is published (or there was nothing to publish).
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_GH_PY = Path.home() / "workspace/custom-connectors/custom.legacy-github/bin/gh.py"


def git(*args, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=check)


def push(refspec: str, attempts: int = 3) -> tuple[bool, str]:
    """Push with retries; the VM's proxy resets SSH connections often enough that a
    single attempt is not a reliable signal (same lesson as the collector's push)."""
    err = ""
    for attempt in range(1, attempts + 1):
        r = git("push", "origin", refspec, check=False)
        if r.returncode == 0:
            return True, ""
        err = (r.stderr or r.stdout).strip()
        print(f"push attempt {attempt} failed (exit {r.returncode}): {err}", file=sys.stderr)
        if attempt < attempts:
            time.sleep(5 * attempt)
    return False, err


def repo_slug() -> str:
    url = git("remote", "get-url", "origin").stdout.strip()
    slug = url.rsplit(":", 1)[-1] if url.startswith("git@") else url.rsplit("github.com/", 1)[-1]
    return slug.removesuffix(".git")


def gh_api(method: str, path: str, payload: dict | None = None) -> dict:
    gh_py = Path(os.environ.get("HOOPS_GH_PY", DEFAULT_GH_PY))
    if not gh_py.exists():
        raise SystemExit(f"gh.py not found at {gh_py}; set HOOPS_GH_PY to the GitHub connector CLI")
    args = ["python3", str(gh_py), "api", method, path]
    tmp = None
    if payload is not None:
        tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
        json.dump(payload, tmp)
        tmp.close()
        args += ["--data", tmp.name]
    try:
        r = subprocess.run(args, capture_output=True, text=True)
    finally:
        if tmp:
            os.unlink(tmp.name)
    if r.returncode != 0:
        raise SystemExit(f"GitHub API {method} {path} failed: {r.stderr.strip() or r.stdout.strip()}")
    return json.loads(r.stdout) if r.stdout.strip() else {}


def main() -> int:
    git("config", "user.name", "hoops-report-bot")
    git("config", "user.email", "actions@users.noreply.github.com")
    git("add", "data/")
    if git("diff", "--cached", "--quiet", check=False).returncode == 0:
        print("no data changes")
        return 0
    day = datetime.now(timezone.utc).strftime("%F")
    msg = f"data: daily update {day}"
    git("commit", "-q", "-m", msg)

    ok, err = push("HEAD:refs/heads/main")
    if ok:
        print("direct push to main accepted")
        return 0
    print(f"direct push to main refused or failed; using the PR route\n{err}")

    stamp = datetime.now(timezone.utc).strftime("%H%M%S")
    head = f"data/run-{day}-vm-{stamp}"
    ok, err = push(f"HEAD:refs/heads/{head}")
    if not ok:
        print(f"could not push {head}: {err}", file=sys.stderr)
        return 1

    slug = repo_slug()
    pr = gh_api("POST", f"repos/{slug}/pulls", {
        "title": msg,
        "head": head,
        "base": "main",
        "body": "Automated data commit from the VM pipeline runner "
                "(scripts/run_pipeline_vm.sh).  Tests, box-order check and pipeline "
                "already passed in that run.",
    })
    number, url = pr["number"], pr["html_url"]
    print(f"opened {url}")

    merged = {}
    for attempt in range(1, 4):
        try:
            merged = gh_api("PUT", f"repos/{slug}/pulls/{number}/merge", {"merge_method": "merge"})
            break
        except SystemExit:
            if attempt == 3:
                raise
            time.sleep(10 * attempt)   # a fresh PR can take a moment to become mergeable
    if not merged.get("merged"):
        print(f"PR #{number} did not merge: {merged.get('message')}", file=sys.stderr)
        return 1
    check = gh_api("GET", f"repos/{slug}/pulls/{number}")
    if not check.get("merged_at"):
        print(f"PR #{number} merge could not be verified on the repo", file=sys.stderr)
        return 1
    print(f"merged {url} as {check['merge_commit_sha'][:12]}")

    try:
        gh_api("DELETE", f"repos/{slug}/git/refs/heads/{head}")
        print(f"deleted branch {head}")
    except SystemExit as e:
        print(f"note: branch {head} not deleted ({e}); harmless, it can be removed later",
              file=sys.stderr)

    r = git("pull", "-q", "--ff-only", check=False)   # tidy the clone for the next run
    if r.returncode != 0:
        print(f"note: local pull after merge failed ({r.stderr.strip()}); "
              "the next run's pull will retry", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
