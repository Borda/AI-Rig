#!/bin/bash
# Code from a public repository at a fixed commit; only this script is uploaded, so it runs on every provider.
# Quote with: --upload <this file> --command 'bash <this file>' --fetch results
# (--include-untracked until git tracks it; --script fits only a few lines, since the question shows them whole)
set -euo pipefail
REPOSITORY=https://github.com/CHANGE_ME/CHANGE_ME.git
COMMIT=CHANGE_ME

# --- required: fail before the setup when the machine is wrong
nvidia-smi

# --- required: install every tool the job uses
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git >/dev/null
RESULTS=$PWD/results
mkdir -p "$RESULTS"

# --- required: a commit, never a branch, so a second run tests the same code
git init -q code
cd code
git fetch -q --depth 1 "$REPOSITORY" "$COMMIT"
git checkout -q FETCH_HEAD
pip install -q -e .

# --- optional: SMOKE=1 proves the setup and stops before the long part
if [ "${SMOKE:-0}" = 1 ]; then echo "smoke exit=0"; exit 0; fi

# --- required: the command, its output shown and kept, its exit status printed
status=0
timeout -k 30 3000 python3 CHANGE_ME.py 2>&1 | tee "$RESULTS/run.log" || status=$?
echo "run exit=$status"
exit "$status"
