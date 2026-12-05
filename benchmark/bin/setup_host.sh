#!/usr/bin/env bash
# Installs, in the user's home and without root, what the host needs:
# micromamba (pinned) and the Snakemake environment (from its lock file
# when it exists). Apptainer must already be installed (see README.md).
#
#   bash benchmark/bin/setup_host.sh
set -euo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd)
MAMBA_VERSION=${MAMBA_VERSION:-2.0.5-0}
BIN=$HOME/.local/bin
export MAMBA_ROOT_PREFIX=${MAMBA_ROOT_PREFIX:-$HOME/micromamba}
mkdir -p "$BIN"
if [ ! -x "$BIN/micromamba" ]; then
  curl -fsSL -o "$BIN/micromamba" \
    "https://github.com/mamba-org/micromamba-releases/releases/download/$MAMBA_VERSION/micromamba-linux-64"
  chmod +x "$BIN/micromamba"
fi
"$BIN/micromamba" --version
LOCK=$HERE/envs/locks/snakemake.lock
if [ -s "$LOCK" ]; then
  "$BIN/micromamba" create --no-rc -y -n q2pb-snakemake -f "$LOCK"
else
  echo "no $LOCK yet: creating from snakemake.yml (run bin/make_locks.sh)" >&2
  "$BIN/micromamba" create --no-rc -y -n q2pb-snakemake -f "$HERE/envs/snakemake.yml"
fi
"$BIN/micromamba" run -n q2pb-snakemake snakemake --version
