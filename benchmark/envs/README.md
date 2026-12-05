# Environments

| File | Where | Content |
|---|---|---|
| `q2-amplicon-2024.10` | both images' QIIME 2 side | the official QIIME 2 amplicon 2024.10 environment file (URL in `bin/make_locks.sh`), the one the validation used |
| `r-microbiome-1.6.0.yml` | R image | microbiome 1.6.0 + phyloseq |
| `tools.yml` | both images, `/opt/tools` | Python (harness), GNU time, curl |
| `snakemake.yml` | host | Snakemake, pandas, matplotlib (not measured) |

`locks/*.lock` are explicit lock files (`micromamba env export --explicit
--md5`: every package URL and checksum) written once by
`bin/make_locks.sh` and committed. Images and the host environment are
built from the lock files only, so a rebuild installs byte-identical
packages.
