"""
Summarises the benchmark: integrity checks first, then performance.

    python summarize.py <results_dir>

Reads <results_dir>/runs/*.json.gz and writes, in <results_dir>:

    runs.tsv        one row per run (scalar measurements)
    laps.tsv        one row per lap segment of every run
    checks.tsv      integrity checks (a failure means the numbers below
                    should not be used before it is explained)
    summary.tsv     per implementation and dataset: medians and IQR
    ratios.tsv      R / QIIME 2, per dataset, with bootstrap 95% CIs over
                    blocks (runs of one block are paired)
    figures/*.png   wall time, peak memory, scaling, lap breakdown
    SUMMARY.md      the tables above, formatted

Warm-up blocks are excluded from every statistic.
"""
import glob
import gzip
import io
import json
import os
import sys

import numpy as np
import pandas as pd

SEED = 20261205
N_BOOT = 2000
# Lap segments that make up "compute the SMDI from a loaded table" on each
# side: name parsing, aggregation to species, CLR, index.
SMDI_SEGMENTS = {"q2-laps": ["core_smdi"], "r": ["build", "glom", "clr", "smdi"]}


def load(results):
    recs = []
    for p in sorted(glob.glob(os.path.join(results, "runs", "*.json.gz"))):
        with gzip.open(p, "rt") as fh:
            recs.append(json.load(fh))
    return recs


def flatten(rec):
    row = {k: v for k, v in rec.items()
           if not isinstance(v, (list, dict)) or k == "loadavg_before"}
    row["loadavg1_before"] = (rec.get("loadavg_before") or [None])[0]
    row.pop("loadavg_before", None)
    for k, v in (rec.get("gnu_time") or {}).items():
        row["gt_" + k] = v
    row["outputs"] = ";".join("%s=%s" % kv for kv in
                              sorted((rec.get("output_sha256") or {}).items()))
    return row


def lap_rows(rec):
    laps = rec.get("laps") or []
    if not laps:
        return []
    rows = []
    prev_real, prev_cpu = rec["start_realtime_ns"], 0
    for lp in laps:
        name = "startup" if lp is laps[0] else lp["name"]
        rows.append({"run_id": rec["run_id"], "impl": rec["impl"],
                     "dataset": rec["dataset"], "block": rec["block"],
                     "segment": name,
                     "wall_s": (lp["real_ns"] - prev_real) / 1e9,
                     "cpu_s": (lp["cpu_ns"] - prev_cpu) / 1e9})
        prev_real, prev_cpu = lp["real_ns"], lp["cpu_ns"]
    rows.append({"run_id": rec["run_id"], "impl": rec["impl"],
                 "dataset": rec["dataset"], "block": rec["block"],
                 "segment": "teardown",
                 "wall_s": (rec["end_realtime_ns"] - prev_real) / 1e9,
                 "cpu_s": np.nan})
    return rows


def checks(runs, laps, results):
    out = []

    def add(name, ok, detail):
        out.append({"check": name, "status": "pass" if ok else "fail",
                    "detail": detail})

    m = runs[~runs["warmup"]]
    done = m[m["skipped"].isna()] if "skipped" in m else m
    bad = done[(done["exit_code"] != 0) | done["timed_out"].astype(bool)]
    add("every measured run exited 0 within the timeout", bad.empty,
        "%d of %d runs; %s" % (len(bad), len(done),
                               ", ".join(bad["run_id"].head(10))))
    if "skipped" in m:
        sk = m[m["skipped"].notna()]
        add("no run skipped after a timeout", sk.empty,
            ", ".join(sorted(set(sk["impl"] + " " + sk["dataset"]))))

    work = done[(done["kind"] != "baseline") & (done["exit_code"] == 0)]
    n_var = 0
    for (impl, ds), g in work.groupby(["impl", "dataset"]):
        n_var += g["outputs"].nunique() > 1
    add("outputs identical in every repeat (deterministic)", n_var == 0,
        "%d (implementation, dataset) pairs vary" % n_var)

    q2 = work[work["impl"].isin(["q2-cli", "q2-laps"])].copy()
    q2["data"] = q2["outputs"].str.replace(r"(^|;)smdi_only\.tsv=[0-9a-f]+",
                                           "", regex=True)
    n_diff = sum(g["data"].nunique() > 1 for _, g in q2.groupby("dataset"))
    add("q2-cli and q2-laps give the same outputs", n_diff == 0,
        "%d datasets differ" % n_diff)

    n_bad, n_cmp = 0, 0
    for d in glob.glob(os.path.join(results, "outputs", "*", "*", "q2-laps")):
        only = os.path.join(d, "smdi_only.tsv")
        ind = os.path.join(d, "indices__indices.tsv")
        if not (os.path.exists(only) and os.path.exists(ind)):
            continue
        a = pd.read_csv(only, sep="\t", index_col=0)["SMDI"]
        b = pd.read_csv(ind, sep="\t", index_col=0, comment="#")["SMDI"]
        b = pd.to_numeric(b.reindex(a.index), errors="coerce")
        n_cmp += 1
        n_bad += not np.allclose(a, b, rtol=0, atol=1e-12, equal_nan=True)
    expected = work["impl"].eq("q2-laps").any()
    add("SMDI-only lap = SMDI column of the full computation",
        n_bad == 0 and (n_cmp > 0 or not expected),
        "%d of %d datasets differ" % (n_bad, n_cmp))

    gt = done.dropna(subset=["gt_maxrss_kb"])
    rel = (gt["gt_maxrss_kb"] - gt["maxrss_kb"]).abs() / gt["maxrss_kb"]
    add("GNU time and wait4 agree on peak RSS (within 2%)",
        bool((rel <= 0.02).all()), "max difference %.2f%%" % (100 * rel.max()))
    clock = (done["wall_s"] - done["wall_realtime_s"]).abs()
    add("no clock step during a run (|monotonic - realtime| < 1 ms)",
        bool((clock < 1e-3).all()), "max %.3f ms" % (1000 * clock.max()))
    period = done["wall_s"] / done["sampler_n"]
    add("sampler interval held (mean period <= 1.5 x nominal)",
        bool((period <= 1.5 * done["sampler_interval_s"]).all()),
        "max mean period %.1f ms" % (1000 * period.max()))
    foreign = done["foreign_busy_s"] / done["wall_s"]
    add("pinned core free of other work (foreign busy < 5% of wall)",
        bool((foreign < 0.05).all()),
        "%d runs above 5%%, max %.1f%%" % ((foreign >= 0.05).sum(),
                                           100 * foreign.max()))
    if not laps.empty:
        # Segments run from process start to process end, so they always
        # add up to the wall time; what can go wrong is a lap outside the
        # run or out of order, i.e. a negative segment.
        neg = laps[laps["wall_s"] < 0]
        add("laps inside the run and in order (no negative segment)",
            neg.empty, "%d negative segments in %d runs"
            % (len(neg), neg["run_id"].nunique()))
    return pd.DataFrame(out)


def iqr(x):
    return np.nanpercentile(x, 75) - np.nanpercentile(x, 25)


def summary(runs, laps):
    m = runs[~runs["warmup"] & (runs["exit_code"] == 0)]
    g = m.groupby(["kind", "dataset", "impl"])
    s = g.agg(n=("wall_s", "size"),
              wall_median_s=("wall_s", "median"), wall_iqr_s=("wall_s", iqr),
              cpu_median_s=("cpu_s", "median"),
              maxrss_median_mib=("maxrss_kb", lambda x: np.median(x) / 1024),
              tree_peak_median_mib=("tree_peak_rss_kb",
                                    lambda x: np.median(x) / 1024),
              outer_wall_median_s=("outer_wall_s", "median"))
    if not laps.empty:
        ml = laps[laps["block"].isin(m["block"].unique())
                  & laps["run_id"].isin(m["run_id"])]
        smdi = []
        for impl, segs in SMDI_SEGMENTS.items():
            x = ml[(ml["impl"] == impl) & ml["segment"].isin(segs)]
            smdi.append(x.groupby(["dataset", "impl", "run_id"])["wall_s"].sum()
                        .groupby(["dataset", "impl"]).median())
        smdi = pd.concat(smdi).rename("smdi_compute_median_s")
        s = s.join(smdi, on=["dataset", "impl"])
    return s.reset_index()


def boot_ratio(num, den, rng):
    """Ratio of medians and its percentile bootstrap CI, resampling pairs."""
    num, den = np.asarray(num), np.asarray(den)
    est = np.median(num) / np.median(den)
    idx = rng.integers(0, len(num), (N_BOOT, len(num)))
    b = np.median(num[idx], axis=1) / np.median(den[idx], axis=1)
    return est, np.percentile(b, 2.5), np.percentile(b, 97.5)


def ratios(runs, laps):
    rng = np.random.default_rng(SEED)
    m = runs[~runs["warmup"] & (runs["exit_code"] == 0)
             & (runs["kind"] != "baseline")]
    smdi = None
    if not laps.empty:
        parts = []
        for impl, segs in SMDI_SEGMENTS.items():
            x = laps[(laps["impl"] == impl) & laps["segment"].isin(segs)]
            parts.append(x.groupby(["dataset", "impl", "block"])["wall_s"].sum())
        smdi = pd.concat(parts).unstack("impl")
    rows = []
    for (kind, ds), g in m.groupby(["kind", "dataset"]):
        p = g.pivot_table(index="block", columns="impl",
                          values=["wall_s", "cpu_s", "maxrss_kb"])
        row = {"kind": kind, "dataset": ds}
        for metric in ("wall_s", "cpu_s", "maxrss_kb"):
            for ref in ("q2-cli", "q2-laps"):
                if (metric, "r") in p and (metric, ref) in p:
                    pair = p[[(metric, "r"), (metric, ref)]].dropna()
                    if len(pair) >= 3:
                        e, lo, hi = boot_ratio(pair.iloc[:, 0], pair.iloc[:, 1],
                                               rng)
                        key = "%s_r_over_%s" % (metric, ref)
                        row.update({key: e, key + "_lo": lo, key + "_hi": hi})
        if smdi is not None and ds in smdi.index.get_level_values(0):
            pair = smdi.loc[ds][["r", "q2-laps"]].dropna()
            pair = pair[pair.index.isin(p.index)]
            if len(pair) >= 3:
                e, lo, hi = boot_ratio(pair["r"], pair["q2-laps"], rng)
                row.update({"smdi_compute_r_over_q2": e,
                            "smdi_compute_r_over_q2_lo": lo,
                            "smdi_compute_r_over_q2_hi": hi})
        rows.append(row)
    return pd.DataFrame(rows)


def figures(runs, laps, summ, results):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig_dir = os.path.join(results, "figures")
    os.makedirs(fig_dir, exist_ok=True)
    colors = {"q2-cli": "#1b6ca8", "q2-laps": "#7fb3d5", "r": "#c0392b"}
    real = summ[summ["kind"] == "real"]
    for metric, label, fname in [
            ("wall_median_s", "Wall time (s, median)", "wall_real.png"),
            ("maxrss_median_mib", "Peak RSS (MiB, median)", "rss_real.png")]:
        p = real.pivot(index="dataset", columns="impl", values=metric)
        fig, ax = plt.subplots(figsize=(7, 0.28 * len(p) + 1.5))
        y = np.arange(len(p))
        for impl in [c for c in colors if c in p]:
            ax.scatter(p[impl], y, label=impl, color=colors[impl], s=18)
        ax.set_yticks(y, [d.split("/", 1)[1] for d in p.index], fontsize=7)
        ax.set_xscale("log")
        ax.set_xlabel(label)
        ax.legend(frameon=False, fontsize=8)
        fig.tight_layout()
        fig.savefig(os.path.join(fig_dir, fname), dpi=150)
        plt.close(fig)

    syn = runs[(runs["kind"] == "synthetic") & ~runs["warmup"]
               & (runs["exit_code"] == 0)].copy()
    if not syn.empty:
        size = syn["dataset"].str.extract(r"s(\d+)-f(\d+)").astype(int)
        syn["cells"] = size[0] * size[1]
        fig, axes = plt.subplots(1, 2, figsize=(9, 3.5))
        for ax, metric, label in [(axes[0], "wall_s", "Wall time (s)"),
                                  (axes[1], "maxrss_kb", "Peak RSS (KiB)")]:
            for impl, g in syn.groupby("impl"):
                med = g.groupby("cells")[metric].median()
                ax.plot(med.index, med.values, "o-", label=impl,
                        color=colors.get(impl), ms=3)
            ax.set_xscale("log")
            ax.set_yscale("log")
            ax.set_xlabel("samples x features")
            ax.set_ylabel(label)
        axes[0].legend(frameon=False, fontsize=8)
        fig.tight_layout()
        fig.savefig(os.path.join(fig_dir, "scaling.png"), dpi=150)
        plt.close(fig)

    if not laps.empty:
        ok = runs.loc[~runs["warmup"] & (runs["kind"] == "real")
                      & (runs["exit_code"] == 0), "run_id"]
        lr = laps[laps["run_id"].isin(ok)]
        med = (lr.groupby(["impl", "segment", "run_id"])["wall_s"].sum()
               .groupby(["impl", "segment"]).median().unstack(0))
        fig, ax = plt.subplots(figsize=(7, 3))
        impls = list(med.columns)
        left = np.zeros(len(impls))
        order = lr.drop_duplicates(["impl", "segment"])["segment"].tolist()
        cmap = plt.get_cmap("tab20")
        for i, seg in enumerate(dict.fromkeys(order)):
            vals = med.loc[seg].fillna(0).to_numpy() if seg in med.index \
                else np.zeros(len(impls))
            ax.barh(impls, vals, left=left, label=seg, color=cmap(i % 20))
            left += vals
        ax.set_xlabel("Median wall time per segment, real datasets (s)")
        ax.legend(frameon=False, fontsize=7, ncol=3)
        fig.tight_layout()
        fig.savefig(os.path.join(fig_dir, "laps.png"), dpi=150)
        plt.close(fig)


def markdown(chk, summ, rat):
    buf = io.StringIO()
    buf.write("# Benchmark summary\n\nGenerated by "
              "`benchmark/scripts/summarize.py`; see `benchmark/README.md` "
              "for the design. Warm-up runs excluded.\n\n## Integrity checks"
              "\n\n")
    buf.write(chk.to_markdown(index=False) + "\n\n")
    buf.write("## Per implementation and dataset\n\n")
    buf.write(summ.to_markdown(index=False, floatfmt=".4g") + "\n\n")
    buf.write("## R / QIIME 2 ratios (median, bootstrap 95% CI over "
              "blocks)\n\n")
    buf.write(rat.to_markdown(index=False, floatfmt=".3g") + "\n")
    return buf.getvalue()


def main(results):
    recs = load(results)
    if not recs:
        raise SystemExit("no runs in %s" % results)
    runs = pd.DataFrame([flatten(r) for r in recs])
    for col, default in (("exit_code", np.nan), ("timed_out", False)):
        if col not in runs:
            runs[col] = default
    laps = pd.DataFrame([row for r in recs if not r.get("warmup")
                         and r.get("exit_code") == 0 for row in lap_rows(r)])
    runs.to_csv(os.path.join(results, "runs.tsv"), sep="\t", index=False)
    laps.to_csv(os.path.join(results, "laps.tsv"), sep="\t", index=False)
    chk = checks(runs, laps, results)
    summ = summary(runs, laps)
    rat = ratios(runs, laps)
    chk.to_csv(os.path.join(results, "checks.tsv"), sep="\t", index=False)
    summ.to_csv(os.path.join(results, "summary.tsv"), sep="\t", index=False)
    rat.to_csv(os.path.join(results, "ratios.tsv"), sep="\t", index=False)
    figures(runs, laps, summ, results)
    with open(os.path.join(results, "SUMMARY.md"), "w") as fh:
        fh.write(markdown(chk, summ, rat))
    print(chk.to_string(index=False))
    return 1 if (chk["status"] == "fail").any() else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
