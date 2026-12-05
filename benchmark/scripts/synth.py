"""
Synthetic tables for the scaling part of the benchmark: how time and
memory grow with the number of samples and features. Only cost is studied
on them; their index values mean nothing.

Features and their taxonomy are drawn without replacement from the union
of the real naive Bayes taxonomies (<inputs>/real/*-nb), so the labels
are realistic eHOMD labels in realistic proportions. When the union is
smaller than the requested number of features, labels are reused under
new feature IDs (recorded in meta.json). Counts per sample: a sparse
log-normal abundance profile (each feature present with a per-feature
probability drawn from Beta(0.5, 3)), sampled multinomially to a
log-normal depth (median 30,000 reads).

    python -I synth.py <inputs_dir> <seed> <samples,...> <features,...>
"""
import glob
import os
import sys

import biom
import numpy as np
import pandas as pd
import qiime2

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from prepare_inputs import write_inputs  # noqa: E402


def pool(inputs):
    frames = [pd.read_csv(p, sep="\t", index_col=0, dtype=str)
              for p in sorted(glob.glob(os.path.join(inputs, "real", "*-nb",
                                                     "taxonomy.tsv")))]
    if not frames:
        raise SystemExit("no real inputs in %s" % inputs)
    tax = pd.concat(frames)
    return tax[~tax.index.duplicated()].sort_index()


def make(tax_pool, n_samples, n_features, rng):
    replace = n_features > len(tax_pool)
    idx = rng.choice(len(tax_pool), n_features, replace=replace)
    taxonomy = tax_pool.iloc[idx].copy()
    taxonomy.index = ["F%06d" % i for i in range(n_features)]
    taxonomy.index.name = "Feature ID"
    mu = rng.lognormal(0.0, 2.0, n_features)
    p_present = rng.beta(0.5, 3.0, n_features)
    depth = np.maximum(1000, rng.lognormal(np.log(30000), 0.5, n_samples)
                       ).astype(int)
    counts = np.zeros((n_features, n_samples))
    for j in range(n_samples):
        w = mu * (rng.random(n_features) < p_present)
        if w.sum() == 0:
            w[rng.integers(n_features)] = 1.0
        counts[:, j] = rng.multinomial(depth[j], w / w.sum())
    keep = counts.sum(axis=1) > 0  # a feature table has no empty features
    table = biom.Table(counts[keep], list(taxonomy.index[keep]),
                       ["S%05d" % j for j in range(n_samples)])
    return table, taxonomy[keep], replace


def main(inputs, seed, samples, features):
    tax_pool = pool(inputs)
    tmp = os.path.join(inputs, "synthetic", ".tmp")
    os.makedirs(tmp, exist_ok=True)
    for n_s in samples:
        for n_f in features:
            name = "s%05d-f%06d" % (n_s, n_f)
            dest = os.path.join(inputs, "synthetic", name)
            if os.path.exists(os.path.join(dest, "meta.json")):
                continue
            rng = np.random.default_rng([seed, n_s, n_f])
            table, taxonomy, replace = make(tax_pool, n_s, n_f, rng)
            t = os.path.join(tmp, "table.qza")
            x = os.path.join(tmp, "taxonomy.qza")
            qiime2.Artifact.import_data("FeatureTable[Frequency]", table).save(t)
            qiime2.Artifact.import_data("FeatureData[Taxonomy]", taxonomy).save(x)
            meta = write_inputs(dest, t, x, "synthetic seed=%d pool=%d "
                                "labels_reused=%s" % (seed, len(tax_pool),
                                                      replace))
            print("%s: %d x %d, nnz %d" % (name, meta["n_samples"],
                                           meta["n_features"], meta["nnz"]),
                  flush=True)
    for f in os.listdir(tmp):
        os.remove(os.path.join(tmp, f))
    os.rmdir(tmp)


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]),
         [int(x) for x in sys.argv[3].split(",")],
         [int(x) for x in sys.argv[4].split(",")])
