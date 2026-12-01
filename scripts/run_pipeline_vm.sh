#!/usr/bin/env bash
# Run the daily pipeline on this VM and publish the data, mirroring the
# daily-pipeline Actions workflow step for step (docs/torvik-fetch.md):
# pytest -> seed from raw-cache -> run_pipeline -> publish.
#
# Why this exists:  GitHub's scheduler ran the workflow hours late or not at
# all on 2026-11-29 and 2026-11-30, and the site stayed a day behind.  The VM
# already fetches the Torvik seed at 05:47 ET (scripts/collect_torvik.py);
# this runner follows at ~05:52 ET and does not depend on Actions timing.
# The Actions schedule stays enabled as a fallback:  a later Actions run over
# the same seed builds identical data and its commit step reports no changes.
#
# Usage:  scripts/run_pipeline_vm.sh
# Expects:  a clone of this repo (it cd's to its own repo root), a .venv
# (created from requirements.txt if missing), push access on origin, and the
# GitHub connector CLI for the PR route (see scripts/publish_data_vm.py).
set -euo pipefail
cd "$(dirname "$0")/.."

# The clone's origin is an SSH alias that needs the user's ssh config.
if [ -z "${GIT_SSH_COMMAND:-}" ] && [ -f "$HOME/.ssh/config" ]; then
  export GIT_SSH_COMMAND="ssh -F $HOME/.ssh/config"
fi

if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
PY=.venv/bin/python

# Start from a clean main, like a fresh Actions checkout:  drop any build
# output a crashed earlier run left behind (data/raw/ is gitignored and is
# not touched), then fast-forward to origin/main.
git fetch -q origin
git checkout -q main
git checkout -q -- data/ 2>/dev/null || true
git clean -fdq data/
git pull -q --ff-only

"$PY" -m pytest -q
"$PY" scripts/seed_raw_cache.py
"$PY" scripts/run_pipeline.py
"$PY" scripts/publish_data_vm.py
echo "VM pipeline run complete"
