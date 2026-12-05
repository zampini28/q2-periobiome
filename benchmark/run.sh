#!/usr/bin/env bash
# Runs the whole benchmark workflow at the lowest CPU and I/O priority, so
# that it yields to everyone else on a shared machine. Start it inside tmux;
# it resumes where it stopped when run again.
#
#   bash benchmark/run.sh [--cores 16] [other snakemake options]
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
export MAMBA_ROOT_PREFIX=${MAMBA_ROOT_PREFIX:-$HOME/micromamba}
MM=${MICROMAMBA:-$HOME/.local/bin/micromamba}
cd "$REPO"
status=0
nice -n 19 ionice -c 3 "$MM" run -n q2pb-snakemake \
  snakemake -s benchmark/Snakefile --cores 16 --rerun-triggers mtime \
  --keep-going --printshellcmds "$@" || status=$?
checks=$(dirname "$0")/results/checks.tsv
if [ -s "$checks" ] && grep -q "	fail	" "$checks"; then
  echo "INTEGRITY CHECKS FAILED: see $checks" >&2
  status=1
fi
exit $status
