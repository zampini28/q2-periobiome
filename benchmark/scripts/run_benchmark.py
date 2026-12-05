"""
Runs the benchmark schedule: every (implementation, dataset) pair once per
block, in a random order that is fixed by the seed, warm-up blocks first.
One run at a time; each run executes measure.py inside the implementation's
container image (container start-up is outside the measurement and is
recorded separately as outer_wall_s).

Resumable: a run whose result file exists is not repeated, and the order
is re-derived from the seed. A pair that times out is not run again in
later blocks (recorded as skipped).

After each run, and outside the measurement, the outputs are hashed
(the data files inside the .qza, not the archives, which carry UUIDs and
timestamps), and the outputs of the first measured block are kept for the
later comparison of results.

    python run_benchmark.py --config config.json [--dry-run]
"""
import argparse
import gzip
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import time
import zipfile

Q2_ENV = "/opt/conda/envs/q2-amplicon-2024.10/bin"
R_ENV = "/opt/conda/envs/r-microbiome-1.6.0/bin"
TOOLS = "/opt/tools/bin"

IMPLS = {
    # name: (image key, kind of input it needs)
    "q2-cli": "q2",
    "q2-laps": "q2",
    "r": "r",
}
BASELINES = {
    # process floors: interpreter start-up and, for qiime, the CLI and
    # plugin loading without any work
    "py-empty": ("q2", [Q2_ENV + "/python", "-I", "-c", "pass"]),
    "qiime-help": ("q2", [Q2_ENV + "/qiime", "periobiome", "--help"]),
    "r-empty": ("r", [R_ENV + "/Rscript", "-e", "0"]),
}


def command(impl, ds, out):
    d = "/inputs/%s" % ds
    if impl == "q2-cli":
        return [Q2_ENV + "/qiime", "periobiome", "collapse-complexes",
                "--i-table", d + "/table.qza",
                "--i-taxonomy", d + "/taxonomy.qza",
                "--o-complex-table", out + "/complexes.qza",
                "--o-indices", out + "/indices.qza",
                "--o-mapping", out + "/mapping.qza"]
    if impl == "q2-laps":
        return [Q2_ENV + "/python", "-I", "/repo/benchmark/workloads/q2_laps.py",
                d + "/table.qza", d + "/taxonomy.qza", out]
    if impl == "r":
        return [R_ENV + "/Rscript", "/repo/benchmark/workloads/smdi.R",
                d + "/table.tsv", d + "/taxonomy.tsv",
                "/inputs/signature.tsv", out + "/smdi.tsv"]
    raise ValueError(impl)


def datasets(inputs):
    """real/<name> and synthetic/<name> folders that hold meta.json."""
    out = []
    for kind in ("real", "synthetic"):
        root = os.path.join(inputs, kind)
        if os.path.isdir(root):
            out += [(kind, "%s/%s" % (kind, n)) for n in sorted(os.listdir(root))
                    if os.path.exists(os.path.join(root, n, "meta.json"))]
    return out


def plan(cfg, inputs):
    """List of runs: dicts with run_id, block, warmup, impl, dataset, kind."""
    ds = datasets(inputs)
    runs = []
    n_blocks = cfg["warmup_blocks"] + max(cfg["repeats_real"],
                                          cfg["repeats_synthetic"])
    for block in range(n_blocks):
        measured = block - cfg["warmup_blocks"]  # < 0: warm-up
        items = [(b, "baseline", "none") for b in BASELINES]
        for kind, name in ds:
            limit = cfg["repeats_%s" % kind]
            if measured < limit:
                items += [(impl, kind, name) for impl in IMPLS]
        random.Random("%s-%d" % (cfg["seed"], block)).shuffle(items)
        for impl, kind, name in items:
            runs.append({
                "run_id": "b%02d__%s__%s" % (block, impl, name.replace("/", "_")),
                "block": block, "warmup": measured < 0,
                "impl": impl, "kind": kind, "dataset": name})
    return runs


def sha256_file(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def qza_data(path):
    """{member file name: bytes} of the data/ folder of a .qza."""
    out = {}
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            parts = name.split("/")
            if len(parts) == 3 and parts[1] == "data" and parts[2]:
                out[parts[2]] = z.read(name)
    return out


def outputs(impl, out_dir):
    """{output name: (sha256, bytes)} of the data a run produced."""
    res = {}
    if impl in ("q2-cli", "q2-laps"):
        for art in ("complexes", "indices", "mapping"):
            p = os.path.join(out_dir, art + ".qza")
            if os.path.exists(p):
                for fname, data in qza_data(p).items():
                    res["%s/%s" % (art, fname)] = data
        p = os.path.join(out_dir, "smdi_only.tsv")
        if os.path.exists(p):
            with open(p, "rb") as fh:
                res["smdi_only.tsv"] = fh.read()
    elif impl == "r":
        p = os.path.join(out_dir, "smdi.tsv")
        if os.path.exists(p):
            with open(p, "rb") as fh:
                res["smdi.tsv"] = fh.read()
    return {k: (hashlib.sha256(v).hexdigest(), v) for k, v in res.items()}


def container_env(image):
    path = (Q2_ENV if image == "q2" else R_ENV) + ":" + TOOLS + ":/usr/bin:/bin"
    env = {
        "PATH": path, "TMPDIR": "/work/tmp",
        "MPLCONFIGDIR": "/home/bench/.mpl", "LC_ALL": "C.UTF-8",
        "LANG": "C.UTF-8", "TZ": "UTC",
        # single-threaded numerical libraries
        "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1",
        "VECLIB_MAXIMUM_THREADS": "1", "R_LIBS_USER": "",
    }
    return [x for k, v in sorted(env.items()) for x in ("--env", "%s=%s" % (k, v))]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    with open(a.config) as fh:
        cfg = json.load(fh)
    work, results = cfg["work_dir"], cfg["results_dir"]
    runs = plan(cfg, cfg["inputs_dir"])
    if a.dry_run:
        for r in runs:
            print(r["run_id"])
        n_warm = sum(r["warmup"] for r in runs)
        print("%d runs (%d warm-up)" % (len(runs), n_warm), file=sys.stderr)
        return 0

    for d in ("home", "tmp", "runs"):
        os.makedirs(os.path.join(work, d), exist_ok=True)
    runs_dir = os.path.join(results, "runs")
    keep_dir = os.path.join(results, "outputs")
    os.makedirs(runs_dir, exist_ok=True)
    images = {k: cfg["images"][k] for k in ("q2", "r")}
    image_sha = {k: sha256_file(v) for k, v in images.items()}
    timed_out = set()
    first_measured = cfg["warmup_blocks"]

    for i, r in enumerate(runs, 1):
        dest = os.path.join(runs_dir, r["run_id"] + ".json.gz")
        if os.path.exists(dest):
            with gzip.open(dest, "rt") as fh:
                prev = json.load(fh)
            if prev.get("timed_out"):
                timed_out.add((r["impl"], r["dataset"]))
            continue
        pair = (r["impl"], r["dataset"])
        if pair in timed_out:
            rec = dict(r, skipped="earlier run timed out")
            with gzip.open(dest, "wt") as fh:
                json.dump(rec, fh)
            continue

        run_dir = os.path.join(work, "runs", r["run_id"])
        shutil.rmtree(run_dir, ignore_errors=True)
        os.makedirs(os.path.join(run_dir, "out"))
        cdir = "/work/runs/%s" % r["run_id"]
        if r["impl"] in BASELINES:
            image, cmd = BASELINES[r["impl"]]
        else:
            image = IMPLS[r["impl"]]
            cmd = command(r["impl"], r["dataset"], cdir + "/out")
        harness = [TOOLS + "/python", "/repo/benchmark/harness/measure.py",
                   "--cpu", str(cfg["cpu"]), "--self-cpu",
                   str(cfg["harness_cpu"]), "--interval",
                   str(cfg["interval_s"]), "--timeout", str(cfg["timeout_s"]),
                   "--laps", cdir + "/laps.tsv", "--out",
                   cdir + "/result.json", "--"] + cmd
        full = ([cfg["apptainer"], "exec", "--cleanenv", "--containall",
                 # persistent HOME (QIIME 2 plugin cache); Apptainer does
                 # not allow HOME to be set with --env
                 "--home", "%s/home:/home/bench" % work, "--pwd", cdir,
                 "--bind", "%s:/repo:ro" % cfg["repo_dir"],
                 "--bind", "%s:/inputs:ro" % cfg["inputs_dir"],
                 "--bind", "%s:/work" % work]
                + container_env(image) + [images[image]] + harness)
        t0 = time.monotonic()
        with open(os.path.join(run_dir, "log.txt"), "w") as log:
            proc = subprocess.run(full, stdout=log, stderr=subprocess.STDOUT)
        outer = time.monotonic() - t0
        res_path = os.path.join(run_dir, "result.json")
        if proc.returncode != 0 or not os.path.exists(res_path):
            with open(os.path.join(run_dir, "log.txt")) as fh:
                tail = fh.read()[-2000:]
            raise SystemExit("harness failed for %s:\n%s" % (r["run_id"], tail))
        with open(res_path) as fh:
            res = json.load(fh)
        outs = outputs(r["impl"], os.path.join(run_dir, "out"))
        rec = dict(r, **res)
        rec.update({
            "outer_wall_s": outer,
            "image": image, "image_sha256": image_sha[image],
            "output_sha256": {k: v[0] for k, v in outs.items()},
            "finished_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
        if rec["exit_code"] != 0:
            with open(os.path.join(run_dir, "log.txt")) as fh:
                rec["log_tail"] = fh.read()[-4000:]
        if rec["timed_out"]:
            timed_out.add(pair)
        if r["block"] == first_measured and outs:
            kd = os.path.join(keep_dir, r["dataset"], r["impl"])
            os.makedirs(kd, exist_ok=True)
            for name, (_, data) in outs.items():
                p = os.path.join(kd, name.replace("/", "__"))
                with open(p, "wb") as fh:
                    fh.write(data)
        with gzip.open(dest + ".part", "wt") as fh:
            json.dump(rec, fh)
        os.replace(dest + ".part", dest)
        shutil.rmtree(run_dir, ignore_errors=True)
        print("%s %4d/%d %-44s exit=%d wall=%.2fs rss=%.0fMiB"
              % (time.strftime("%H:%M:%S"), i, len(runs), r["run_id"],
                 rec["exit_code"], rec["wall_s"], rec["maxrss_kb"] / 1024),
              flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
