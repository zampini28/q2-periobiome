"""Tests of the benchmark machinery that run anywhere (Linux, Python 3.8+):

    python -m pytest benchmark/tests

The calibration against known workloads (benchmark/calibration) is the
test of the measurements themselves; one quick pass of it runs here.
"""
import gzip
import json
import os
import shutil
import subprocess
import sys
import zipfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(BENCH, "harness"))
sys.path.insert(0, os.path.join(BENCH, "scripts"))
import measure  # noqa: E402
import run_benchmark  # noqa: E402

CFG = {"seed": 1, "warmup_blocks": 1, "repeats_real": 3,
       "repeats_synthetic": 2}


def fake_inputs(tmp_path, real=("a-nb", "b-nb"), synthetic=("s1",)):
    for kind, names in (("real", real), ("synthetic", synthetic)):
        for n in names:
            d = tmp_path / kind / n
            d.mkdir(parents=True)
            (d / "meta.json").write_text("{}")
    return str(tmp_path)


def test_measure_simple_command(tmp_path):
    res = measure.measure([sys.executable, "-c", "pass"], cpu=0,
                          laps=str(tmp_path / "laps.tsv"))
    assert res["exit_code"] == 0
    assert 0 < res["wall_s"] < 10
    assert res["maxrss_kb"] > 1000
    assert res["tree_peak_rss_kb"] > 0
    assert res["laps"] == []


def test_measure_exit_code_and_timeout(tmp_path):
    res = measure.measure([sys.executable, "-c", "import sys; sys.exit(3)"])
    assert res["exit_code"] == 3 and not res["timed_out"]
    res = measure.measure(["sleep", "5"], timeout=0.3)
    assert res["timed_out"] and res["wall_s"] < 3


def test_laps_are_read(tmp_path):
    lf = str(tmp_path / "laps.tsv")
    code = ("import os, time\n"
            "f = open(os.environ['BENCH_LAPS'], 'a')\n"
            "f.write('a\\t%d\\t%d\\n' % (time.time_ns(), time.process_time_ns()))\n"
            "f.write('b\\t%d\\t%d\\n' % (time.time_ns(), time.process_time_ns()))\n")
    res = measure.measure([sys.executable, "-c", code], laps=lf)
    assert [lp["name"] for lp in res["laps"]] == ["a", "b"]
    assert res["start_realtime_ns"] <= res["laps"][0]["real_ns"] \
        <= res["laps"][1]["real_ns"] <= res["end_realtime_ns"]


def test_siblings_include_cpu():
    assert 0 in measure.siblings(0)


def test_plan_blocks(tmp_path):
    inputs = fake_inputs(tmp_path)
    runs = run_benchmark.plan(CFG, inputs)
    n_impl, n_base = len(run_benchmark.IMPLS), len(run_benchmark.BASELINES)
    # blocks: 1 warm-up + 3 measured; synthetic only in the first 2 + warm-up
    per_block = [n_base + 3 * n_impl] * 3 + [n_base + 2 * n_impl]
    for b, n in enumerate(per_block):
        assert sum(r["block"] == b for r in runs) == n
    assert [r["warmup"] for r in runs if r["block"] == 0] == [True] * per_block[0]
    assert len({r["run_id"] for r in runs}) == len(runs)
    # the order is fixed by the seed and differs between blocks
    assert runs == run_benchmark.plan(CFG, inputs)
    order = [[(r["impl"], r["dataset"]) for r in runs if r["block"] == b]
             for b in (1, 2)]
    assert order[0] != order[1] and sorted(order[0]) == sorted(order[1])


def test_qza_data_ignores_metadata(tmp_path):
    def qza(path, uuid, data):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("%s/metadata.yaml" % uuid, "uuid: %s" % uuid)
            z.writestr("%s/provenance/action/action.yaml" % uuid, uuid)
            z.writestr("%s/data/indices.tsv" % uuid, data)
    a, b = str(tmp_path / "a.qza"), str(tmp_path / "b.qza")
    qza(a, "u1", "x\t1\n")
    qza(b, "u2", "x\t1\n")
    assert run_benchmark.qza_data(a) == run_benchmark.qza_data(b) \
        == {"indices.tsv": b"x\t1\n"}


def test_command_paths():
    cmd = run_benchmark.command("r", "real/a-nb", "/work/runs/x/out")
    assert cmd[1].endswith("smdi.R") and "/inputs/real/a-nb/table.tsv" in cmd
    cmd = run_benchmark.command("q2-cli", "real/a-nb", "/o")
    assert cmd[:3] == [run_benchmark.Q2_ENV + "/qiime", "periobiome",
                       "collapse-complexes"]


def _record(run_id, impl, dataset, block, wall, out="h1", laps=None):
    start = 1_000_000_000
    return {"run_id": run_id, "impl": impl, "dataset": dataset,
            "kind": dataset.split("/")[0], "block": block,
            "warmup": block == 0, "exit_code": 0, "timed_out": False,
            "wall_s": wall, "wall_realtime_s": wall, "cpu_s": wall,
            "user_s": wall, "sys_s": 0.0, "maxrss_kb": 100_000,
            "tree_peak_rss_kb": 101_000, "outer_wall_s": wall + 0.3,
            "sampler_n": int(wall / 0.01), "sampler_interval_s": 0.01,
            "foreign_busy_s": 0.0, "gnu_time": {"maxrss_kb": 100_500},
            "start_realtime_ns": start,
            "end_realtime_ns": start + int(wall * 1e9),
            "laps": laps or [], "output_sha256": {"smdi.tsv": out}}


def test_summarize_end_to_end(tmp_path):
    pytest.importorskip("pandas")
    pytest.importorskip("matplotlib")
    pytest.importorskip("tabulate")
    import summarize
    runs = tmp_path / "runs"
    runs.mkdir()
    recs = []
    for b in range(4):
        start = 1_000_000_000
        r_laps = [{"name": n, "real_ns": start + int(t * 1e9), "cpu_ns": int(t * 1e9)}
                  for n, t in [("start", 0.1), ("libraries", 1.0), ("read", 1.1),
                               ("build", 1.2), ("glom", 1.8), ("clr", 1.9),
                               ("smdi", 1.95), ("write", 1.96)]]
        recs.append(_record("b%d_r" % b, "r", "real/a-nb", b, 2.0 + 0.01 * b,
                            laps=r_laps))
        q_laps = [{"name": n, "real_ns": start + int(t * 1e9), "cpu_ns": int(t * 1e9)}
                  for n, t in [("start", 0.05), ("import", 0.6), ("load", 0.7),
                               ("view", 0.75), ("core_all", 0.85),
                               ("core_smdi", 0.9), ("wrap", 0.95), ("save", 0.98)]]
        recs.append(_record("b%d_q" % b, "q2-laps", "real/a-nb", b, 1.0 + 0.01 * b,
                            laps=q_laps))
        recs.append(_record("b%d_c" % b, "q2-cli", "real/a-nb", b, 4.0 + 0.01 * b))
    for rec in recs:
        with gzip.open(runs / (rec["run_id"] + ".json.gz"), "wt") as fh:
            json.dump(rec, fh)
    assert summarize.main(str(tmp_path)) in (0, 1)
    import pandas as pd
    chk = pd.read_csv(tmp_path / "checks.tsv", sep="\t").set_index("check")
    assert chk.loc["laps inside the run and in order (no negative segment)",
                   "status"] == "pass"
    # no kept outputs in this fake run: the SMDI-only check cannot pass
    assert chk.loc["SMDI-only lap = SMDI column of the full computation",
                   "status"] == "fail"
    assert chk.loc["outputs identical in every repeat (deterministic)",
                   "status"] == "pass"
    rat = pd.read_csv(tmp_path / "ratios.tsv", sep="\t")
    # R 2.0x s vs q2-laps 1.0x s; SMDI compute: R 0.85 s vs q2 0.05 s
    assert rat["wall_s_r_over_q2-laps"].iloc[0] == pytest.approx(2.0, rel=0.02)
    assert rat["smdi_compute_r_over_q2"].iloc[0] == pytest.approx(17.0, rel=0.02)
    assert (tmp_path / "figures" / "laps.png").exists()


def test_calibration_quick(tmp_path):
    """Measurements against known answers (Python workloads; R when an
    Rscript is on the PATH)."""
    cmd = [sys.executable, os.path.join(BENCH, "calibration", "calibrate.py"),
           "--cpu", str(os.cpu_count() - 1), "--quick",
           "--workdir", str(tmp_path), "--out", str(tmp_path / "c.tsv")]
    if os.cpu_count() > 1:
        cmd += ["--self-cpu", str(os.cpu_count() - 2)]
    if shutil.which("Rscript"):
        cmd += ["--rscript", shutil.which("Rscript")]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout[-3000:]
