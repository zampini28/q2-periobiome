# Allocates and touches N MiB, holds it, then exits: Rscript alloc.R N [hold_s]
# numeric() zero-fills, so every page is written once. (x[] <- 1 would
# allocate a temporary copy of the same size and inflate the peak.)
args <- commandArgs(trailingOnly = TRUE)
hold <- if (length(args) > 1) as.numeric(args[2]) else 0.3
x <- numeric(as.numeric(args[1]) * 1024 * 1024 / 8)
Sys.sleep(hold)
invisible(length(x))
