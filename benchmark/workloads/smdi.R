# SMDI computed as the original R workflow does it (Chen, Marsh & Al-Hebshi
# 2022): R package microbiome 1.6.0, transform(x, "clr"), then the mean CLR
# of the dysbiotic species minus that of the normobiotic species. The CLR
# and index steps are those of q2_periobiome/tests/data/microbiome_reference.R,
# the script the plugin is tested against.
#
# Species labels are built the way an R user would build them from a
# QIIME 2 taxonomy, with no synonym, HMT or clade handling (that is the
# plugin's addition, and the later comparison of results measures it):
#   * the taxonomy string is split on ";" into ranks by their prefix
#     (k__ p__ c__ o__ f__ g__ s__), the prefix removed and "_" -> " ";
#   * Species = "Genus epithet" when the s__ field is an epithet (eHOMD),
#     or the s__ field itself when it already starts with a capital letter;
#   * reads are merged by species with phyloseq::tax_glom(ps, "Species"),
#     with its default NArm = TRUE: features without a species are dropped;
#   * species names repeated under different higher ranks are summed;
#   * signature species absent from the table enter as all-zero rows (they
#     receive the pseudocount), as in microbiome_reference.R.
#
# Laps (see benchmark/workloads/q2_laps.py for the Python side):
#   start      R up, before any package (startup = start - process spawn)
#   libraries  microbiome and phyloseq attached
#   read       feature table, taxonomy and signature read
#   build      taxonomy parsed, phyloseq object built
#   glom       tax_glom to species
#   clr        absent signature species added, microbiome CLR
#   smdi       index computed
#   write      result written
#
#   Rscript smdi.R <table.tsv> <taxonomy.tsv> <signature.tsv> <out.tsv>
laps_file <- Sys.getenv("BENCH_LAPS")
# Byte-compiled now so that R's JIT does not compile it during the first
# laps (~40 ms; see benchmark/calibration).
lap <- compiler::cmpfun(function(name) {
  if (nzchar(laps_file)) {
    pt <- proc.time()
    cat(sprintf("%s\t%.0f\t%.0f\n", name, as.numeric(Sys.time()) * 1e9,
                (pt[["user.self"]] + pt[["sys.self"]]) * 1e9),
        file = laps_file, append = TRUE)
  }
})
lap("start")

suppressMessages({
  library(microbiome)
  library(phyloseq)
})
stopifnot(as.character(packageVersion("microbiome")) == "1.6.0")
lap("libraries")

args <- commandArgs(trailingOnly = TRUE)
stopifnot(length(args) == 4)
# Feature table as written by `biom convert --to-tsv`: a comment line, then
# "#OTU ID" and one column per sample.
counts <- as.matrix(read.delim(args[1], skip = 1, row.names = 1,
                               check.names = FALSE, comment.char = ""))
tax <- read.delim(args[2], row.names = 1, check.names = FALSE,
                  stringsAsFactors = FALSE, comment.char = "")
sig <- read.delim(args[3], stringsAsFactors = FALSE)
lap("read")

ranks <- c(k = "Kingdom", p = "Phylum", c = "Class", o = "Order",
           f = "Family", g = "Genus", s = "Species")
parse_one <- function(s) {
  out <- setNames(rep(NA_character_, length(ranks)), ranks)
  for (field in trimws(strsplit(s, ";", fixed = TRUE)[[1]])) {
    key <- substr(field, 1, 1)
    value <- gsub("_", " ", sub("^[a-z]__", "", field))
    if (grepl("^[a-z]__", field) && key %in% names(ranks) && nzchar(value))
      out[[ranks[[key]]]] <- value
  }
  epithet <- out[["Species"]]
  if (!is.na(epithet) && !grepl("^[A-Z]", epithet))
    out[["Species"]] <- if (is.na(out[["Genus"]])) NA_character_ else
      paste(out[["Genus"]], epithet)
  out
}
taxmat <- t(vapply(tax[rownames(counts), "Taxon"], parse_one,
                   character(length(ranks)), USE.NAMES = FALSE))
dimnames(taxmat) <- list(rownames(counts), unname(ranks))
ps <- phyloseq(otu_table(counts, taxa_are_rows = TRUE), tax_table(taxmat))
lap("build")

ps_species <- tax_glom(ps, "Species")
lap("glom")

species <- as.vector(tax_table(ps_species)[, "Species"])
by_species <- rowsum(abundances(ps_species), species)
absent <- setdiff(sig$taxon, rownames(by_species))
full <- rbind(by_species,
              matrix(0, length(absent), ncol(by_species),
                     dimnames = list(absent, colnames(by_species))))
clr <- abundances(microbiome::transform(
  phyloseq(otu_table(full, taxa_are_rows = TRUE)), "clr"))
lap("clr")

dys <- sig$taxon[sig$direction == "dysbiotic"]
nor <- sig$taxon[sig$direction == "normobiotic"]
smdi <- colMeans(clr[dys, , drop = FALSE]) - colMeans(clr[nor, , drop = FALSE])
lap("smdi")

write.table(data.frame(sample = names(smdi),
                       SMDI = sprintf("%.17g", smdi),
                       absent_signature_taxa = length(absent)),
            args[4], sep = "\t", quote = FALSE, row.names = FALSE)
lap("write")
