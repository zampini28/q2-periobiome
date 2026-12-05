"""
Checks that the R workload (benchmark/workloads/smdi.R) computes the same
SMDI as q2_periobiome/tests/data/microbiome_reference.R, the reference the
plugin is tested against (microbiome 1.6.0), on that script's simulated
table. Taxonomy strings are written eHOMD style (g__Genus; s__epithet), so
smdi.R has to rebuild the species names from them.

    python check_r_reference.py <Rscript> <repo_dir> <work_dir> <report.tsv>

Standard library only. Exit status 1 if any sample differs by more than
1e-10.
"""
import json
import os
import subprocess
import sys

TOL = 1e-10


def main(rscript, repo, work, report):
    with open(os.path.join(repo, "q2_periobiome", "tests", "data",
                           "microbiome_reference.json")) as fh:
        ref = json.load(fh)
    os.makedirs(work, exist_ok=True)
    taxa, samples = ref["taxa"], ref["samples"]
    counts = ref["counts"]  # taxa x samples
    present = [i for i, row in enumerate(counts) if sum(row) > 0]
    table = os.path.join(work, "table.tsv")
    taxonomy = os.path.join(work, "taxonomy.tsv")
    with open(table, "w") as fh:
        fh.write("# Constructed from biom file\n#OTU ID\t%s\n" % "\t".join(samples))
        for n, i in enumerate(present):
            fh.write("F%02d\t%s\n" % (n, "\t".join("%g" % c for c in counts[i])))
    with open(taxonomy, "w") as fh:
        fh.write("Feature ID\tTaxon\tConfidence\n")
        for n, i in enumerate(present):
            genus, epithet = taxa[i].split(" ", 1)
            fh.write("F%02d\tk__Bacteria; g__%s; s__%s\t1.0\n"
                     % (n, genus, epithet.replace(" ", "_")))
    out = os.path.join(work, "smdi.tsv")
    subprocess.run([rscript, os.path.join(repo, "benchmark", "workloads",
                                          "smdi.R"),
                    table, taxonomy,
                    os.path.join(repo, "q2_periobiome", "data",
                                 "smdi_chen2022_species.tsv"), out],
                   check=True)
    with open(out) as fh:
        next(fh)
        got = {ln.split("\t")[0]: float(ln.split("\t")[1]) for ln in fh}
    rows, bad = [], 0
    for s, exp in zip(samples, ref["smdi"]):
        diff = abs(got[s] - exp)
        bad += diff > TOL
        rows.append("%s\t%.17g\t%.17g\t%.3g\t%s"
                    % (s, exp, got[s], diff, "pass" if diff <= TOL else "fail"))
    with open(report, "w") as fh:
        fh.write("sample\treference\tsmdi_R\tabs_diff\tstatus\n")
        fh.write("\n".join(rows) + "\n")
    print("%d samples, %d differ by more than %g" % (len(rows), bad, TOL))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:5]))
