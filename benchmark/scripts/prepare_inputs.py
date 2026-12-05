"""
Benchmark inputs from the processed validation cohorts. For every cohort
and classifier (nb, vsearch), <inputs>/real/<cohort>-<classifier>/ gets:

    table.qza, taxonomy.qza   for the QIIME 2 workloads (copies)
    table.tsv                 the same table as `biom convert --to-tsv`
    taxonomy.tsv              the same taxonomy (Feature ID, Taxon, ...)
    meta.json                 sizes and sha256 of every file

and <inputs>/signature.tsv is the plugin's 49-species SMDI signature, read
by the R workload. Both sides therefore read the same counts and labels.
Runs in the QIIME 2 environment:

    python -I prepare_inputs.py <data_dir> <cohorts.tsv> <inputs_dir>
"""
import csv
import hashlib
import json
import os
import shutil
import sys

import biom
import pandas as pd
import qiime2
from q2_periobiome import _methods

CLASSIFIERS = ("nb", "vsearch")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def write_inputs(dest, table_qza, taxonomy_qza, source):
    """Writes the four input files and meta.json into `dest`."""
    os.makedirs(dest, exist_ok=True)
    shutil.copyfile(table_qza, os.path.join(dest, "table.qza"))
    shutil.copyfile(taxonomy_qza, os.path.join(dest, "taxonomy.qza"))
    table = qiime2.Artifact.load(table_qza).view(biom.Table)
    taxonomy = qiime2.Artifact.load(taxonomy_qza).view(pd.DataFrame)
    with open(os.path.join(dest, "table.tsv"), "w") as fh:
        fh.write(table.to_tsv())
    taxonomy.to_csv(os.path.join(dest, "taxonomy.tsv"), sep="\t",
                    index_label="Feature ID")
    features = set(table.ids(axis="observation"))
    missing = features - set(taxonomy.index)
    if missing:
        raise SystemExit("%s: %d features without taxonomy"
                         % (dest, len(missing)))
    meta = {
        "source": source,
        "n_samples": int(table.shape[1]),
        "n_features": int(table.shape[0]),
        "nnz": int(table.nnz),
        "total_reads": float(table.sum()),
        "sha256": {f: sha256(os.path.join(dest, f))
                   for f in ("table.qza", "taxonomy.qza", "table.tsv",
                             "taxonomy.tsv")},
    }
    with open(os.path.join(dest, "meta.json"), "w") as fh:
        json.dump(meta, fh, indent=1)
    return meta


def main(data, cohorts_tsv, inputs):
    os.makedirs(inputs, exist_ok=True)
    shutil.copyfile(_methods.SMDI_SPECIES, os.path.join(inputs, "signature.tsv"))
    with open(cohorts_tsv) as fh:
        cohorts = [row["cohort"] for row in csv.DictReader(fh, delimiter="\t")]
    for cohort in cohorts:
        out = os.path.join(data, cohort, "out")
        for clf in CLASSIFIERS:
            dest = os.path.join(inputs, "real", "%s-%s" % (cohort, clf))
            if os.path.exists(os.path.join(dest, "meta.json")):
                continue
            meta = write_inputs(dest, os.path.join(out, "table.qza"),
                                os.path.join(out, "taxonomy-%s.qza" % clf),
                                "%s/%s" % (cohort, clf))
            print("%s-%s: %d samples x %d features"
                  % (cohort, clf, meta["n_samples"], meta["n_features"]),
                  flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:4])
