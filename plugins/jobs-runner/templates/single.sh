#!/bin/bash
# One job: setup, one command, results in one folder.
# Quote with: --upload <this file> --upload <the program it runs> --command 'bash <this file>' --fetch results
# (--include-untracked until git tracks it; --script fits only a few lines, since the question shows them whole)
set -euo pipefail

# --- required: fail before the setup when the machine is wrong
nvidia-smi

# --- required: install every tool the job uses; a slim image has neither git nor uv
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git procps >/dev/null
pip install -q "torch==CHANGE_ME"

# --- required: one folder for everything that comes back
RESULTS=$PWD/results
mkdir -p "$RESULTS"

# --- optional: SMOKE=1 proves the setup and stops before the long part
python3 -c 'import torch; assert torch.cuda.is_available(); print("setup ok", torch.__version__)'
if [ "${SMOKE:-0}" = 1 ]; then echo "smoke exit=0"; exit 0; fi

# --- required: the command, its output shown and kept, its exit status printed
status=0
timeout -k 30 3000 python3 CHANGE_ME.py 2>&1 | tee "$RESULTS/run.log" || status=$?
echo "run exit=$status"
exit "$status"
