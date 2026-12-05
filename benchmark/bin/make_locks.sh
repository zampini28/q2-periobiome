#!/usr/bin/env bash
# Solves every environment once and writes explicit lock files (package
# URLs and MD5s) to benchmark/envs/locks/. Run once, on linux-64, then
# commit the lock files; images and the host environment are built from
# them only. --no-rc: channels come from the environment files alone, never
# from a personal ~/.condarc (which may add Anaconda's "defaults").
#
#   bash benchmark/bin/make_locks.sh
set -euo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd)
MM=${MICROMAMBA:-$HOME/.local/bin/micromamba}
export MAMBA_ROOT_PREFIX=${MAMBA_ROOT_PREFIX:-$HOME/micromamba}
Q2_URL=https://data.qiime2.org/distro/amplicon/qiime2-amplicon-2024.10-py310-linux-conda.yml
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$HERE/envs/locks"

curl -fsSL -o "$HERE/envs/q2-amplicon-2024.10.yml" "$Q2_URL"
for spec in q2-amplicon-2024.10 r-microbiome-1.6.0 tools snakemake; do
  echo "== $spec"
  "$MM" create --no-rc -y -p "$TMP/$spec" -f "$HERE/envs/$spec.yml" \
    > "$TMP/$spec.log" 2>&1 || { tail -40 "$TMP/$spec.log" >&2; exit 1; }
  # Packages installed by pip are not in an explicit lock: refuse them.
  pip_installed=$(grep -lx pip "$TMP/$spec"/lib/python*/site-packages/*.dist-info/INSTALLER \
                  2>/dev/null || true)
  if [ -n "$pip_installed" ]; then
    echo "pip-installed packages in $spec, not captured by the lock:" >&2
    echo "$pip_installed" >&2
    exit 1
  fi
  {
    echo "# $spec: solved $(date -u +%Y-%m-%dT%H:%M:%SZ) by $("$MM" --version) from envs/$spec.yml"
    "$MM" env export --no-rc -p "$TMP/$spec" --explicit --md5
  } > "$HERE/envs/locks/$spec.lock"
  rm -rf "$TMP/$spec"
  if grep -q "repo.anaconda.com" "$HERE/envs/locks/$spec.lock"; then
    echo "$spec.lock contains packages from repo.anaconda.com" >&2
    exit 1
  fi
done
ls -l "$HERE/envs/locks"
