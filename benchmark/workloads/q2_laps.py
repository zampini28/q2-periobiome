"""
q2-periobiome collapse-complexes through the QIIME 2 Python API, with laps.

Does what `qiime periobiome collapse-complexes` does, step by step, so
that each step can be timed (the CLI cannot be instrumented without
changing the plugin):

    start      interpreter up (startup = start - process spawn)
    import     qiime2, biom, pandas and the plugin imported
    load       input artifacts loaded (unzipped, validated)
    view       inputs transformed to biom.Table / pandas.DataFrame
    core_all   collapse_complexes(): complexes, SMDI, SMDI_simplified,
               PC2014 and QC columns (the plugin's computation)
    core_smdi  compute_smdi() for the 49-species SMDI only (name parsing,
               aggregation to species, CLR, index): the part comparable
               with the R workload; computed a second time on purpose
    wrap       outputs transformed back to QIIME 2 formats
    save       output artifacts written (.qza)

Not done here, unlike the CLI: provenance of an action call and the
command-line layer (click, plugin cache). The difference between this
workload and `q2-cli` measures them.

    python -I q2_laps.py <table.qza> <taxonomy.qza> <out_dir>
"""
import os
import sys
import time

_LAPS = os.environ.get("BENCH_LAPS")


def lap(name):
    if _LAPS:
        with open(_LAPS, "a") as fh:
            fh.write("%s\t%d\t%d\n" % (name, time.time_ns(),
                                       time.process_time_ns()))


lap("start")
import warnings  # noqa: E402

import biom  # noqa: E402
import pandas as pd  # noqa: E402
import qiime2  # noqa: E402
from q2_periobiome import _methods as m  # noqa: E402
lap("import")

table_path, taxonomy_path, out = sys.argv[1:4]
os.makedirs(out, exist_ok=True)
table_a = qiime2.Artifact.load(table_path)
taxonomy_a = qiime2.Artifact.load(taxonomy_path)
lap("load")

table = table_a.view(biom.Table)
taxonomy = taxonomy_a.view(pd.DataFrame)
lap("view")

with warnings.catch_warnings():
    warnings.simplefilter("ignore")  # absent SMDI taxa; as with the CLI
    complexes, indices, mapping = m.collapse_complexes(table, taxonomy)
lap("core_all")

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    smdi, _ = m.compute_smdi(table, taxonomy, m.load_signature(m.SMDI_SPECIES),
                             m.load_synonyms())
lap("core_smdi")

outputs = [
    qiime2.Artifact.import_data("SocranskyComplexes", complexes),
    qiime2.Artifact.import_data("PeriodontalIndices", indices),
    qiime2.Artifact.import_data("SocranskyMapping", mapping),
]
lap("wrap")

for name, artifact in zip(["complexes", "indices", "mapping"], outputs):
    artifact.save(os.path.join(out, name + ".qza"))
lap("save")

# Not timed as part of the work (after the last lap): the SMDI-only result,
# kept to check that core_smdi equals the SMDI column of core_all.
smdi.rename("SMDI").to_frame().to_csv(os.path.join(out, "smdi_only.tsv"),
                                      sep="\t", index_label="sample",
                                      float_format="%.17g")
