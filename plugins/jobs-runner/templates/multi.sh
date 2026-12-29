#!/bin/bash
# Several experiments on one machine: one setup, a failed one does not stop the others.
# Quote with: --upload <this file> --upload <the program it runs> --command 'bash <this file>' --fetch results
# (--include-untracked until git tracks it; --script fits only a few lines, since the question shows them whole)
set -euo pipefail

# --- required: fail before the setup when the machine is wrong
nvidia-smi

# --- required: install every tool the job uses; pin versions
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git procps >/dev/null
pip install -q "torch==CHANGE_ME"
RESULTS=$PWD/results
mkdir -p "$RESULTS"

# --- optional: SMOKE=1 proves the setup and stops before the long part
python3 -c 'import torch; assert torch.cuda.is_available(); print("setup ok", torch.__version__)'
if [ "${SMOKE:-0}" = 1 ]; then echo "smoke exit=0"; exit 0; fi

# --- required: one status line per experiment, all of them again at the end
SUMMARY="" FAILED=0
experiment() { # name, seconds, command...
  local name=$1 limit=$2 code=0
  shift 2
  echo "== $name started $(date -u +%T)"
  timeout -k 30 "$limit" "$@" >"$RESULTS/$name.log" 2>&1 || code=$?
  tail -n 5 "$RESULTS/$name.log"
  [ "$code" = 0 ] || FAILED=1
  SUMMARY+="$name exit=$code"$'\n'
  echo "== $name exit=$code"
}

experiment baseline 1200 python3 CHANGE_ME.py --mode baseline
experiment variant 1200 python3 CHANGE_ME.py --mode variant

printf '%s' "$SUMMARY" | tee "$RESULTS/summary.txt"
exit "$FAILED"
