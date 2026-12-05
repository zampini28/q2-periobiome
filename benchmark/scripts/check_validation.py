"""
Compares a re-run of the validation with the committed results, so that
the benchmark inputs are known to be the data the validation reported.
Compares qc.tsv and every samples/*.tsv: same rows (by the first column(s)
that identify them), same values; numbers within `tol` (relative).

    python check_validation.py <committed_results> <rerun_results> <report.tsv>

Writes one row per file: rows only in one side, numeric cells compared,
cells that differ, largest relative difference, text cells that differ.
Exit status 1 if any file is missing or differs beyond `tol`.
"""
import glob
import os
import sys

import numpy as np
import pandas as pd

TOL = 1e-6
KEYS = {"qc.tsv": ["cohort", "classifier"]}


def compare(a_path, b_path, keys):
    a = pd.read_csv(a_path, sep="\t", dtype=str, keep_default_na=False)
    b = pd.read_csv(b_path, sep="\t", dtype=str, keep_default_na=False)
    keys = keys or [a.columns[0]]
    a, b = a.set_index(keys), b.set_index(keys)
    only_a = len(a.index.difference(b.index))
    only_b = len(b.index.difference(a.index))
    common = a.index.intersection(b.index)
    cols = [c for c in a.columns if c in b.columns]
    a, b = a.loc[common, cols], b.loc[common, cols]
    n_num = n_diff = n_text = 0
    max_rel = 0.0
    for c in cols:
        x = pd.to_numeric(a[c], errors="coerce")
        y = pd.to_numeric(b[c], errors="coerce")
        num = x.notna() & y.notna()
        n_num += int(num.sum())
        if num.any():
            xv, yv = x[num].to_numpy(float), y[num].to_numpy(float)
            rel = np.abs(xv - yv) / np.maximum(np.abs(xv), 1e-12)
            rel[(xv == 0) & (yv == 0)] = 0.0
            n_diff += int((rel > TOL).sum())
            max_rel = max(max_rel, float(rel.max()))
        n_text += int((a[c][~num] != b[c][~num]).sum())
    missing_cols = sorted(set(a.columns) ^ set(b.columns))
    return {"rows_common": len(common), "rows_only_committed": only_a,
            "rows_only_rerun": only_b, "numeric_cells": n_num,
            "numeric_differ": n_diff, "max_rel_diff": max_rel,
            "text_differ": n_text, "columns_differ": ",".join(missing_cols)}


def main(committed, rerun, report):
    names = ["qc.tsv"] + sorted(
        os.path.join("samples", os.path.basename(p))
        for p in glob.glob(os.path.join(committed, "samples", "*.tsv")))
    rows, bad = [], False
    for name in names:
        a, b = os.path.join(committed, name), os.path.join(rerun, name)
        if not os.path.exists(b):
            rows.append({"file": name, "status": "missing in re-run"})
            bad = True
            continue
        r = compare(a, b, KEYS.get(name))
        ok = not (r["rows_only_committed"] or r["rows_only_rerun"]
                  or r["numeric_differ"] or r["text_differ"]
                  or r["columns_differ"])
        bad |= not ok
        rows.append(dict({"file": name, "status": "same" if ok else "differs"},
                         **r))
    pd.DataFrame(rows).to_csv(report, sep="\t", index=False)
    print(pd.DataFrame(rows).to_string(index=False))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
