# Benchmark: q2-periobiome vs the original R computation of the SMDI

This folder measures how long q2-periobiome takes, how much CPU and memory
it uses, and how this compares with the R code that defined the SMDI
(Chen, Marsh & Al-Hebshi 2022: R package **microbiome 1.6.0**). It runs on
every dataset of the validation (16 cohorts × 2 classifiers) and on
synthetic tables of growing size. It also keeps every output, so that the
results of the two implementations can be compared later. That comparison
is not part of this benchmark.

## What is compared

| Name | What runs | Input |
|---|---|---|
| `q2-cli` | `qiime periobiome collapse-complexes`, end to end | `table.qza`, `taxonomy.qza` |
| `q2-laps` | the same steps through the QIIME 2 Python API, with laps ([`workloads/q2_laps.py`](workloads/q2_laps.py)) | same |
| `r` | the SMDI with microbiome 1.6.0, with laps ([`workloads/smdi.R`](workloads/smdi.R)) | the same table and taxonomy as TSV |
| `py-empty`, `qiime-help`, `r-empty` | interpreter start-up only, and QIIME 2 CLI with plugin loading | none |

**Scope.** Only the SMDI has an original R implementation. The plugin's
other outputs (Socransky complexes, PC2014, QC columns) have none, and
writing one only to benchmark it would compare our code with our own code.
Comparisons are therefore made at two levels:

* **End to end** (`wall_s`, `cpu_s`, peak memory). The plugin computes
  every index, R only the SMDI, so the totals are not like for like. They
  answer "what does running it cost".
* **SMDI only** (laps). The q2 lap `core_smdi` (name parsing, aggregation
  to species, CLR, index) is compared with the R laps
  `build + glom + clr + smdi` (taxonomy parsing, `tax_glom`, CLR,
  index). This is the like-for-like comparison.

**The R workload** reproduces what the original R workflow does, and
nothing more:

* `transform(x, "clr")` from microbiome 1.6.0, then the mean CLR of the
  dysbiotic species minus that of the normobiotic species;
* signature species absent from the table enter as zeros, as in
  `q2_periobiome/tests/data/microbiome_reference.R`;
* species labels are built as an R user would build them: split the
  QIIME 2 taxonomy on `;`, `Genus epithet`, then
  `phyloseq::tax_glom(ps, "Species")` with its default `NArm = TRUE`
  (features without a species are dropped);
* no synonym, HMT number or clade handling. That is what the plugin adds,
  and the later comparison of results will measure it.

[`scripts/check_r_reference.py`](scripts/check_r_reference.py) checks that
this workload gives the same SMDI as `microbiome_reference.R` (within
1e-10) before anything is measured.

## What is measured, and how

Each run executes [`harness/measure.py`](harness/measure.py) inside the
implementation's container image. The container's own start-up is
therefore outside the measurement; it is recorded separately as
`outer_wall_s`. The harness records three independent sources:

| Source | Quantities |
|---|---|
| `wait4(2)` on the child | user and system CPU, peak RSS of the largest process, page faults, context switches, block I/O |
| GNU time (`-o`) | the same, from a second program (cross-check) |
| a sampler thread, every 10 ms through `/proc` | RSS summed over the whole process tree (the only source that sees concurrent child processes), memory over time, `rchar`/`wchar`, frequency of the pinned CPU |

Wall time is measured with `CLOCK_MONOTONIC` around fork and wait. Laps
are lines (name, `CLOCK_REALTIME` ns, own CPU ns) that the workload
appends to the file named by `$BENCH_LAPS`. The harness records
`CLOCK_REALTIME` at start and end too, which places the laps on the run's
time axis and splits off start-up (spawn → first lap) and teardown (last
lap → exit).

**Experimental design**

* One warm-up block, then 10 measured blocks on real data (5 on synthetic
  data). Every (implementation, dataset) pair runs once per block, in a
  random order fixed by the seed: a randomised complete block design, so
  that drift in machine state hits every implementation alike. Ratios are
  computed between runs of the same block (paired), with percentile
  bootstrap 95% CIs over blocks.
* One run at a time. The measured process is pinned to one core
  (`cpu`) and the harness to another (`harness_cpu`). Numerical
  libraries are limited to one thread.
* Clean environment inside the container (`--cleanenv --containall`).
  `HOME` (`--home`) and `TMPDIR` persist across runs, so the QIIME 2 plugin cache is
  warm, as it is for a user after the first call. The warm-up block builds
  it.
* Outputs are hashed after every run (the data files inside the `.qza`,
  not the archives, which carry UUIDs and timestamps). The outputs of the
  first measured block are kept in `results/outputs/` for the comparison
  of results.
* A run that exceeds `timeout_s` is killed, and later repeats of that pair
  are skipped (recorded as such).

## Is the measuring right? Checks

1. **Calibration** ([`calibration/calibrate.py`](calibration/calibrate.py))
   runs workloads whose answers are known, inside each image, on the
   benchmark's cores, before and after the benchmark. A failed check stops
   the workflow. The checks:
   * memory: allocate 100, 500 and 1000 MiB in Python and in R, and the
     peak minus the 0 MiB baseline must match within 3% (wait4, GNU time
     and sampler separately);
   * process tree: a parent and a child holding memory at the same time,
     where the sampler must see the sum and wait4 the largest process;
   * CPU: a 2 s spin must give 2 s of CPU and wall ≈ CPU, and `sleep 1`
     must give 1 s of wall and no CPU; GNU time must agree with wait4;
     monotonic and realtime clocks must agree;
   * sampler: keeps its 10 ms period, and adds < 1% to wall time;
   * repeatability, as the data are analysed (medians): CPU time of a 1 s
     spin must have CV < 1% (precision of the measurement), and wall time
     IQR/median < 2% (typical-run stability). Rare stalls (the process
     waits and the core idles, wall − CPU > 20 ms) are counted and
     reported but not gated. They also occur outside containers on the
     server, and every benchmark run records its own wall − CPU gap;
   * laps: known sleep/spin segments in Python and R within 5 ms (12 ms
     in R), laps inside the run, cost of one lap < 50 µs;
   * I/O: writing and reading back 200 MiB must appear as 200 MiB of
     `wchar` and `rchar` above the interpreter's own (within 2%). Block
     counts are reported, not required: 0 on tmpfs.

   What calibration caught while it was being set up:
   * `x[] <- 1` in R silently allocated a second copy of the vector;
   * R's JIT compiler made the first two lap calls cost about 40 ms. The
     R workload therefore compiles its lap function when it is defined;
   * the sampler counted a reaped child's I/O twice, because the kernel
     adds it to the parent's counters. It now keeps the largest sum over
     live processes;
   * a gate on the wall-time CV of 10 runs failed now and then because of
     single stalls of the machine (CPU time CV was 0.1%), hence the gates
     above.
2. **The R workload** equals the reference R script (above).
3. **The inputs** are the validation's data: the validation is re-run
   and `scripts/check_validation.py` compares `qc.tsv` and every
   `samples/*.tsv` with the committed `validation/results/`. This check
   reports, but does not block: DADA2 may differ in the last digits.
4. **Integrity of the runs** (`results/checks.tsv`, from
   `scripts/summarize.py`): every run exited 0; outputs identical in
   every repeat; `q2-cli` and `q2-laps` give identical outputs; the
   SMDI-only lap equals the SMDI column of the full computation; GNU time
   and wait4 agree on peak RSS; no clock step; sampler period held; no
   negative lap segment; other users' load on the pinned core (and its
   hyper-thread sibling) below 5% of the wall time.

## Reproducibility

* **Environments.** Explicit lock files (`envs/locks/*.lock`: every package
  URL and MD5), solved once by `bin/make_locks.sh` and committed. See
  [`envs/README.md`](envs/README.md).
* **Images.** Apptainer images (`containers/*.def`) built from the lock
  files and this repository's commit, which is recorded in the image
  labels. Building needs no root (`--fakeroot`).
* **Workflow.** Snakemake ([`Snakefile`](Snakefile), settings in
  [`config.yaml`](config.yaml)). Every step resumes where it stopped.
* **Provenance** before and after the benchmark (`results/provenance/`):
  CPU model, governor, RAM, kernel, image hashes, every package of every
  environment, `qiime info`, R `sessionInfo()`, git commit.

### Running it

On the benchmark machine (Linux x86-64, Apptainer ≥ 1.2 with
`--fakeroot`, about 60 GB of disk for raw reads, which are kept):

```bash
git clone <this repository> && cd q2-periobiome
bash benchmark/bin/setup_host.sh     # micromamba + Snakemake, in $HOME
bash benchmark/bin/make_locks.sh     # only once; commit envs/locks/
tmux new -s bench
bash benchmark/run.sh                # nice 19, ionice idle; resumable
```

Paths are set in `config.yaml` (override with `--config key=value`).
`run.sh` runs Snakemake at the lowest CPU and I/O priority.

On a workstation, only the light checks are needed:

```bash
python -m pytest benchmark/tests     # harness, schedule, summary, quick calibration
```

## Results

`results/` (copied from `<work_dir>/results` at the end of the workflow;
raw per-run records stay in `<work_dir>/results/runs/`):

| File | Content |
|---|---|
| `SUMMARY.md` | checks and tables |
| `checks.tsv` | integrity checks |
| `runs.tsv`, `laps.tsv` | every run and every lap segment |
| `summary.tsv` | per implementation and dataset: medians and IQR |
| `ratios.tsv` | R / QIIME 2 ratios with bootstrap 95% CIs |
| `figures/` | wall time, peak memory, scaling, lap breakdown |
| `calibration/`, `checks/`, `provenance/` | the checks above |
| `outputs/<dataset>/<implementation>/` | outputs for the later comparison of results |

## Known limits

* **Shared machine.** Runs are at nice 19 and idle I/O class, at the
  request of the machine's users. CPU time is not affected by priority,
  but wall time is when another process competes for the same core. That
  is detected per run (`foreign_busy_s`, the core's busy time that is not
  ours, including the hyper-thread sibling) and reported.
* **CPU frequency** cannot be fixed without root (governor `schedutil`,
  turbo on). The frequency of the pinned core is recorded per run.
  Interleaved blocks spread its effect over all implementations alike.
* **Caches are warm** (page cache, plugin cache): dropping them needs
  root. This is the situation of a user running the tool a second time.
* **Kernel cgroup accounting is not used.** On the server's kernel (5.15)
  cgroup v2 has no `memory.peak`, and the cpu and io controllers are not
  delegated to users. The sampler sums the tree's RSS instead.
* **R 3.6-era software vs a 2024 Python stack.** microbiome 1.6.0 needs
  Bioconductor 3.10. That is the cost of running the original code today,
  not of R as such.
* **Containers add about 4.5 ms to every process start** on the server:
  without root, the image is mounted through FUSE (`squashfuse_ll`). This
  was measured with a 1 s spin: median wall − CPU of 5.5 ms in the
  container against 1.0 ms on the host. It is the same for every
  implementation.
* `q2-laps` differs from `q2-cli` by the command-line layer and action
  provenance. The difference between the two measures that layer.
