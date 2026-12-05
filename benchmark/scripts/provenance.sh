#!/usr/bin/env bash
# Records the hardware, operating system, container images and software
# versions of a benchmark stage.
#
#   bash provenance.sh <apptainer> <q2.sif> <r.sif> <repo_dir> <out_dir>
set -uo pipefail
APPTAINER=$1 Q2=$2 R=$3 REPO=$4 OUT=$5
mkdir -p "$OUT"
{
  echo "date_utc	$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "hostname	$(hostname)"
  echo "kernel	$(uname -r)"
  echo "os	$(. /etc/os-release && echo "$PRETTY_NAME")"
  echo "cpu_model	$(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2 | xargs)"
  echo "cpus	$(nproc --all)"
  echo "mem_total_kb	$(awk '/MemTotal/ {print $2}' /proc/meminfo)"
  echo "governor	$(cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor 2>/dev/null)"
  echo "turbo_disabled	$(cat /sys/devices/system/cpu/intel_pstate/no_turbo 2>/dev/null)"
  echo "loadavg	$(cut -d' ' -f1-3 /proc/loadavg)"
  echo "apptainer	$("$APPTAINER" --version)"
  echo "git_commit	$(git -C "$REPO" rev-parse HEAD)"
  echo "git_dirty	$(git -C "$REPO" status --porcelain --untracked-files=no | wc -l)"
  echo "q2_image_sha256	$(sha256sum "$Q2" | cut -d' ' -f1)"
  echo "r_image_sha256	$(sha256sum "$R" | cut -d' ' -f1)"
} > "$OUT/host.tsv"
lscpu > "$OUT/lscpu.txt"
cat /proc/meminfo > "$OUT/meminfo.txt"
for img in "$Q2" "$R"; do
  name=$(basename "$img" .sif)
  "$APPTAINER" inspect "$img" > "$OUT/$name.inspect.txt" 2>&1
  "$APPTAINER" exec --cleanenv "$img" bash -c \
    'for e in /opt/tools /opt/conda/envs/*; do echo "## $e"; micromamba list -p "$e" --explicit --md5; done' \
    > "$OUT/$name.packages.txt" 2>&1
done
"$APPTAINER" exec --cleanenv "$Q2" \
  /opt/conda/envs/q2-amplicon-2024.10/bin/qiime info > "$OUT/qiime-info.txt" 2>&1
"$APPTAINER" exec --cleanenv "$R" \
  /opt/conda/envs/r-microbiome-1.6.0/bin/Rscript -e \
  'suppressMessages({library(microbiome); library(phyloseq)}); sessionInfo()' \
  > "$OUT/r-sessionInfo.txt" 2>&1
echo "provenance written to $OUT"
