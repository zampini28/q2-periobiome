# Known lap durations in R: sleep 0.2 s, spin 0.3 s CPU, sleep 0.1 s.
# The lap function is byte-compiled when defined, as in the benchmark
# workload: otherwise R's JIT compiles it during its first two calls
# (~40 ms), which would be charged to the first measured segment.
laps_file <- Sys.getenv("BENCH_LAPS")
lap <- compiler::cmpfun(function(name) {
  if (nzchar(laps_file)) {
    pt <- proc.time()
    cat(sprintf("%s\t%.0f\t%.0f\n", name, as.numeric(Sys.time()) * 1e9,
                (pt[["user.self"]] + pt[["sys.self"]]) * 1e9),
        file = laps_file, append = TRUE)
  }
})
cpu <- function() { pt <- proc.time(); pt[["user.self"]] + pt[["sys.self"]] }
lap("start")
Sys.sleep(0.2)
lap("slept")
t0 <- cpu()
while (cpu() - t0 < 0.3) NULL
lap("spun")
Sys.sleep(0.1)
lap("slept2")
