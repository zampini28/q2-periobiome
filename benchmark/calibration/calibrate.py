"""
Calibration of the measuring harness against workloads whose answer is
known (benchmark/calibration/workloads). Every check prints one row:

    check  source  expected  measured  tolerance  status  note

status is pass, fail (the benchmark must not be run) or warn (a quantity
that depends on the file system or the machine, reported but not
required). Run it in every container image, on the CPU the benchmark will
use, before and after the benchmark:

    python calibrate.py --cpu 23 --self-cpu 22 --workdir /scratch \
        --rscript /opt/conda/envs/r/bin/Rscript --out calibration.tsv

Exit status 1 if any check fails.
"""
import argparse
import os
import statistics
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "harness"))
from measure import measure  # noqa: E402

W = os.path.join(HERE, "workloads")
MiB = 1024  # KiB per MiB


class Report:
    def __init__(self):
        self.rows = []

    def add(self, check, source, expected, measured, tol, ok, soft=False,
            note=""):
        status = "pass" if ok else ("warn" if soft else "fail")
        self.rows.append([check, source, _f(expected), _f(measured),
                          _f(tol), status, note])
        print("%-34s %-10s exp=%-12s got=%-12s tol=%-8s %s %s"
              % (check, source, _f(expected), _f(measured), _f(tol), status,
                 note), flush=True)

    def close(self, check, source, expected, measured, tol, soft=False,
              note=""):
        ok = measured is not None and abs(measured - expected) <= tol
        self.add(check, source, expected, measured, tol, ok, soft, note)

    @property
    def failed(self):
        return [r for r in self.rows if r[5] == "fail"]

    def write(self, path):
        with open(path, "w") as fh:
            fh.write("check\tsource\texpected\tmeasured\ttolerance\tstatus"
                     "\tnote\n")
            for r in self.rows:
                fh.write("\t".join(str(x) for x in r) + "\n")


def _f(x):
    if isinstance(x, float):
        return "%.6g" % x
    return "" if x is None else str(x)


def mib(kb):
    return None if kb is None else kb / MiB


def run(cmd, a, laps=None, sample=True):
    res = measure(cmd, cpu=a.cpu, laps=laps, interval=a.interval,
                  timeout=600, sample=sample)
    if res["exit_code"] != 0:
        raise RuntimeError("calibration workload failed: %s" % cmd)
    return res


def memory_sources(res):
    out = {"wait4": mib(res["maxrss_kb"]),
           "sampler": mib(res.get("tree_peak_rss_kb"))}
    if res["gnu_time"]:
        out["gnu_time"] = mib(res["gnu_time"]["maxrss_kb"])
    return out


def check_memory(rep, a, label, base_cmd, sizes):
    """Peak RSS of allocating N MiB minus the peak of allocating 0 MiB."""
    base = memory_sources(run(base_cmd + ["0"], a))
    for n in sizes:
        got = memory_sources(run(base_cmd + [str(n)], a))
        for src, val in got.items():
            if val is None or base.get(src) is None:
                continue
            rep.close("%s alloc %d MiB" % (label, n), src, float(n),
                      val - base[src], max(0.03 * n, 8.0),
                      note="baseline %.1f MiB" % base[src])


def check_family(rep, a, py):
    """Concurrent parent (A) and child (B): only the tree sampler sees A+B;
    wait4 and GNU time report the largest single process."""
    A, B = a.family
    base = memory_sources(run([py, os.path.join(W, "alloc.py"), "0"], a))
    res = run([py, os.path.join(W, "family.py"), str(A), str(B)], a)
    got = memory_sources(res)
    rep.close("tree sum parent %d + child %d" % (A, B), "sampler",
              float(A + B), got["sampler"] - 2 * base["sampler"],
              max(0.03 * (A + B), 16.0),
              note="peak procs %d" % res["tree_peak_procs"])
    for src in ("wait4", "gnu_time"):
        if src in got:
            rep.close("largest process (child %d)" % B, src, float(B),
                      got[src] - base[src], max(0.03 * B, 8.0))


def check_cpu(rep, a, py):
    base = run([py, os.path.join(W, "spin.py"), "0"], a)
    res = run([py, os.path.join(W, "spin.py"), str(a.spin)], a)
    rep.close("spin %.1f s CPU" % a.spin, "wait4", a.spin,
              res["cpu_s"] - base["cpu_s"], 0.02 * a.spin + 0.03)
    if res["gnu_time"]:
        g = res["gnu_time"]
        rep.close("GNU time = wait4 (user+sys)", "gnu_time", res["cpu_s"],
                  g["user_s"] + g["sys_s"], 0.02 + 0.005 * res["cpu_s"])
        rep.close("GNU time = monotonic (wall)", "gnu_time", res["wall_s"],
                  g["elapsed_s"], 0.02)
    ratio = res["wall_s"] / res["cpu_s"]
    rep.add("core not contended (wall/cpu)", "wait4", 1.0, ratio, 0.05,
            ratio <= 1.05, note="foreign busy %.3f s"
            % res.get("foreign_busy_s", float("nan")))
    rep.close("monotonic = realtime clock", "clocks", res["wall_s"],
              res["wall_realtime_s"], 0.001)
    n_exp = res["wall_s"] / a.interval
    rep.add("sampler keeps its interval", "sampler", n_exp,
            float(res["sampler_n"]), 0.3 * n_exp,
            res["sampler_n"] >= 0.7 * n_exp,
            note="mean period %.2f ms"
            % (1000 * res["wall_s"] / max(res["sampler_n"], 1)))
    if res.get("freq_mhz_mean") is None:
        rep.add("CPU frequency readable", "sysfs", "yes", "no", "", False,
                soft=True)

    sleep = run(["sleep", "1"], a)
    rep.close("sleep 1 s: wall", "monotonic", 1.0, sleep["wall_s"], 0.05)
    rep.add("sleep 1 s: no CPU", "wait4", 0.0, sleep["cpu_s"], 0.02,
            sleep["cpu_s"] <= 0.02)


def check_repeatability(rep, a, py):
    """The benchmark is analysed with medians, so the gates are: CPU time
    (the measurement itself) must be precise, and typical wall times
    stable (IQR / median). Rare stalls of the machine (the process waits,
    the core idles) are counted and reported, not gated: every benchmark
    run records its own wall - CPU gap."""
    cmd = [py, os.path.join(W, "spin.py"), "1"]
    runs = [run(cmd, a) for _ in range(a.repeats)]
    wall = [r["wall_s"] for r in runs]
    cpu = [r["cpu_s"] for r in runs]
    cv_cpu = statistics.stdev(cpu) / statistics.mean(cpu)
    rep.add("CPU time precision, CV (spin 1 s x%d)" % a.repeats, "wait4",
            0.0, cv_cpu, 0.01, cv_cpu <= 0.01)
    q = statistics.quantiles(wall, n=4)
    spread = (q[2] - q[0]) / statistics.median(wall)
    rep.add("wall stability, IQR/median (spin 1 s x%d)" % a.repeats,
            "monotonic", 0.0, spread, 0.02, spread <= 0.02)
    cv_wall = statistics.stdev(wall) / statistics.mean(wall)
    stalls = [w - c for w, c in zip(wall, cpu) if w - c > 0.02]
    rep.add("wall CV, stalls (wall - CPU > 20 ms)", "monotonic", 0.0,
            cv_wall, "", not stalls, soft=True,
            note="%d of %d runs stalled%s" % (
                len(stalls), len(wall),
                ", max %.0f ms" % (1000 * max(stalls)) if stalls else ""))
    without = [run(cmd, a, sample=False)["wall_s"]
               for _ in range(a.repeats)]
    over = statistics.median(wall) / statistics.median(without) - 1
    rep.add("sampler overhead on wall", "monotonic", 0.0, over, 0.01,
            abs(over) <= 0.01)


def check_laps(rep, a, py, rscript, workdir):
    jobs = [("python", [py, os.path.join(W, "laps.py"), "1000"], 0.005)]
    if rscript:
        jobs.append(("R", [rscript, os.path.join(W, "laps.R")], 0.012))
    for label, cmd, tol in jobs:
        lf = os.path.join(workdir, "calib-laps-%s.tsv" % label)
        res = run(cmd, a, laps=lf)
        laps = {}
        for lp in res["laps"]:
            laps.setdefault(lp["name"], lp)  # first occurrence
        seg = lambda x, y, k: (laps[y][k] - laps[x][k]) / 1e9  # noqa: E731
        rep.close("%s lap sleep 0.2 s" % label, "laps", 0.2,
                  seg("start", "slept", "real_ns"), tol)
        rep.close("%s lap spin 0.3 s (CPU)" % label, "laps", 0.3,
                  seg("slept", "spun", "cpu_ns"), tol)
        rep.close("%s lap spin 0.3 s (wall)" % label, "laps", 0.3,
                  seg("slept", "spun", "real_ns"), tol + 0.01)
        rep.close("%s lap sleep 0.1 s" % label, "laps", 0.1,
                  seg("spun", "slept2", "real_ns"), tol)
        first = res["laps"][0]["real_ns"]
        last = res["laps"][-1]["real_ns"]
        inside = (res["start_realtime_ns"] <= first
                  and last <= res["end_realtime_ns"])
        rep.add("%s laps inside the measured run" % label, "laps", "yes",
                "yes" if inside else "no", "", inside,
                note="startup %.1f ms, teardown %.1f ms"
                % ((first - res["start_realtime_ns"]) / 1e6,
                   (res["end_realtime_ns"] - last) / 1e6))
        if "end" in laps:
            n = sum(1 for lp in res["laps"] if lp["name"] == "loop")
            per = (laps["end"]["real_ns"] - laps["slept2"]["real_ns"]) / n
            rep.add("python cost of one lap", "laps", 0.0, per / 1e3, 50.0,
                    per / 1e3 <= 50.0, note="microseconds")


def check_io(rep, a, py, workdir):
    n = a.io_mib
    path = os.path.join(workdir, "calib-io.bin")
    base = run([py, os.path.join(W, "writeio.py"), "0", path], a)
    res = run([py, os.path.join(W, "writeio.py"), str(n), path], a)
    for key in ("wchar", "rchar"):
        rep.close("write+read %d MiB: %s" % (n, key), "sampler", float(n),
                  (res[key] - base[key]) / 2**20, 0.02 * n + 1.0)
    blocks = res["oublock"] * 512 / 2**20
    rep.add("write %d MiB: block output" % n, "wait4", float(n), blocks,
            0.05 * n, blocks >= 0.95 * n, soft=True,
            note="0 on tmpfs and some overlay file systems")


def check_r_memory(rep, a, rscript):
    check_memory(rep, a, "R", [rscript, os.path.join(W, "alloc.R")],
                 a.sizes)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cpu", type=int, required=True)
    ap.add_argument("--self-cpu", type=int)
    ap.add_argument("--python", default=sys.executable,
                    help="interpreter for the Python workloads")
    ap.add_argument("--rscript", help="Rscript for the R workloads")
    ap.add_argument("--workdir", required=True,
                    help="writable directory on the benchmark file system")
    ap.add_argument("--interval", type=float, default=0.01)
    ap.add_argument("--out", required=True)
    ap.add_argument("--quick", action="store_true",
                    help="smaller sizes and fewer repeats (smoke test)")
    a = ap.parse_args(argv)
    if a.self_cpu is not None:
        os.sched_setaffinity(0, {a.self_cpu})
    if a.quick:
        a.sizes, a.family, a.spin, a.repeats, a.io_mib = \
            [50, 200], (50, 100), 1.0, 5, 50
    else:
        a.sizes, a.family, a.spin, a.repeats, a.io_mib = \
            [100, 500, 1000], (200, 300), 2.0, 10, 200
    os.makedirs(a.workdir, exist_ok=True)

    rep = Report()
    host = subprocess.run(["uname", "-a"], capture_output=True,
                          text=True).stdout.strip()
    print("# %s; cpu %d, sampler cpu %s" % (host, a.cpu, a.self_cpu))
    check_memory(rep, a, "python", [a.python, os.path.join(W, "alloc.py")],
                 a.sizes)
    if a.rscript:
        check_r_memory(rep, a, a.rscript)
    check_family(rep, a, a.python)
    check_cpu(rep, a, a.python)
    check_repeatability(rep, a, a.python)
    check_laps(rep, a, a.python, a.rscript, a.workdir)
    check_io(rep, a, a.python, a.workdir)
    rep.write(a.out)
    print("%d checks, %d failed, %d warnings"
          % (len(rep.rows), len(rep.failed),
             sum(r[5] == "warn" for r in rep.rows)))
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
