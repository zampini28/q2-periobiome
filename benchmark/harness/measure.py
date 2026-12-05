"""
Runs one command and measures it (Linux only, standard library only, so
that the same file runs inside every container image).

Three independent sources are recorded, so that each can be checked
against the others (see benchmark/calibration/calibrate.py):

* the kernel's resource usage of the child, from wait4(2): user and system
  CPU time, peak resident set size (largest single process), page faults,
  context switches and block I/O;
* GNU time (-o file), when available: the same quantities as reported by a
  second program;
* a sampler thread that walks the child's process tree every
  `interval` seconds through /proc and sums the resident set size of all
  live descendants (the only one of the three that sees the *sum* of
  concurrent processes), their cumulative I/O (rchar/wchar: the largest
  live-tree sum seen; I/O after the last sample is missed) and the clock
  frequency of the CPU the child is pinned to.

Wall time is taken from CLOCK_MONOTONIC around fork and wait. The command
may append laps (name, CLOCK_REALTIME ns, own CPU ns) to the file given in
the BENCH_LAPS environment variable; CLOCK_REALTIME is recorded here too,
so laps can be placed on the same time axis, and a clock step during the
run is detected by comparing both clocks.

The child is pinned to one CPU (`cpu`) and the sampler should run on
another one (the caller pins this process), so that sampling does not
steal time from the measured process.

    python measure.py --cpu 23 --out result.json [--laps laps.tsv] -- cmd ...
"""
import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

PAGE = os.sysconf("SC_PAGE_SIZE")
CLK_TCK = os.sysconf("SC_CLK_TCK")

# GNU time fields: elapsed s, user s, system s, max RSS KiB, major faults,
# minor faults, involuntary and voluntary context switches, file system
# inputs and outputs (512-byte blocks), exit status.
GNU_TIME_FORMAT = "%e %U %S %M %F %R %c %w %I %O %x"
GNU_TIME_KEYS = ["elapsed_s", "user_s", "sys_s", "maxrss_kb", "majflt",
                 "minflt", "nivcsw", "nvcsw", "inblock", "oublock", "exit"]


def children(pid):
    """Direct children of every thread of `pid` (empty if it is gone)."""
    out = []
    try:
        tids = os.listdir("/proc/%d/task" % pid)
    except OSError:
        return out
    for tid in tids:
        try:
            with open("/proc/%d/task/%s/children" % (pid, tid)) as fh:
                out.extend(int(c) for c in fh.read().split())
        except OSError:
            pass
    return out


def tree(pid):
    """`pid` and all its live descendants."""
    seen, stack = [], [pid]
    while stack:
        p = stack.pop()
        seen.append(p)
        stack.extend(children(p))
    return seen


def rss_kb(pid):
    """Resident set size of one process in KiB (None if it is gone)."""
    try:
        with open("/proc/%d/statm" % pid) as fh:
            return int(fh.read().split()[1]) * PAGE // 1024
    except (OSError, IndexError, ValueError):
        return None


def io_counters(pid):
    """rchar and wchar (bytes passed to read/write calls) of one process."""
    try:
        with open("/proc/%d/io" % pid) as fh:
            fields = dict(line.split(":") for line in fh if ":" in line)
        return int(fields["rchar"]), int(fields["wchar"])
    except (OSError, KeyError, ValueError):
        return None


def cpu_freq_mhz(cpu):
    try:
        with open("/sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq"
                  % cpu) as fh:
            return int(fh.read()) / 1000.0
    except (OSError, ValueError):
        return None


def cpu_ticks(cpus):
    """Busy and total jiffies of each CPU in `cpus`, from /proc/stat."""
    out = {}
    with open("/proc/stat") as fh:
        for line in fh:
            name = line.split(" ", 1)[0]
            if name.startswith("cpu") and name[3:].isdigit() \
                    and int(name[3:]) in cpus:
                v = [int(x) for x in line.split()[1:]]
                idle = v[3] + v[4]  # idle + iowait
                out[int(name[3:])] = (sum(v[:8]) - idle, sum(v[:8]))
    return out


def siblings(cpu):
    """Hyper-thread siblings of `cpu` (including itself)."""
    path = ("/sys/devices/system/cpu/cpu%d/topology/thread_siblings_list"
            % cpu)
    try:
        with open(path) as fh:
            text = fh.read().strip()
    except OSError:
        return [cpu]
    out = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out.extend(range(int(a), int(b or a) + 1))
    return out


class Sampler(threading.Thread):
    """Samples the process tree of `pid` every `interval` seconds."""

    def __init__(self, pid, interval, cpu, keep=2000):
        super().__init__(daemon=True)
        self.pid, self.interval, self.cpu = pid, interval, cpu
        self.stop = threading.Event()
        self.series = []          # (t since start s, tree RSS KiB, n procs)
        self.peak_kb = 0
        self.peak_procs = 0
        self.rchar = 0            # max over samples of the live-tree sum
        self.wchar = 0
        self.freqs = []
        self.n = 0
        self.keep = keep
        self.t0 = time.monotonic()

    def run(self):
        while not self.stop.is_set():
            self.sample()
            self.stop.wait(self.interval)

    def sample(self):
        pids = tree(self.pid)
        total = rchar = wchar = 0
        for p in pids:
            r = rss_kb(p)
            if r is not None:
                total += r
            c = io_counters(p)
            if c is not None:
                rchar += c[0]
                wchar += c[1]
        # Sum over live processes only: when a child is reaped, the kernel
        # adds its counters to its parent's, so the sum is conserved, while
        # keeping a dead child's last value would count it twice.
        self.rchar = max(self.rchar, rchar)
        self.wchar = max(self.wchar, wchar)
        f = cpu_freq_mhz(self.cpu)
        if f is not None:
            self.freqs.append(f)
        self.n += 1
        self.peak_kb = max(self.peak_kb, total)
        self.peak_procs = max(self.peak_procs, len(pids))
        self.series.append((round(time.monotonic() - self.t0, 4), total,
                            len(pids)))

    def downsampled(self):
        """At most `keep` points, always keeping the peak."""
        s = self.series
        if len(s) <= self.keep:
            return s
        step = len(s) / self.keep
        idx = {int(i * step) for i in range(self.keep)}
        idx.add(max(range(len(s)), key=lambda i: s[i][1]))
        return [s[i] for i in sorted(idx)]


def read_laps(path):
    laps = []
    if path and os.path.exists(path):
        with open(path) as fh:
            for line in fh:
                parts = line.rstrip("\n").split("\t")
                if len(parts) == 3:
                    laps.append({"name": parts[0],
                                 "real_ns": int(float(parts[1])),
                                 "cpu_ns": int(float(parts[2]))})
    return laps


def read_gnu_time(path):
    try:
        with open(path) as fh:
            lines = [ln for ln in fh.read().splitlines() if ln.strip()]
        # GNU time prefixes "Command exited with non-zero status N" lines
        values = lines[-1].split()
        if len(values) != len(GNU_TIME_KEYS):
            return None
        return {k: float(v) for k, v in zip(GNU_TIME_KEYS, values)}
    except (OSError, IndexError, ValueError):
        return None


def measure(cmd, cpu=None, laps=None, interval=0.01, timeout=None,
            env=None, cwd=None, gnu_time=True, sample=True):
    env = dict(os.environ if env is None else env)
    if laps:
        if os.path.exists(laps):
            os.remove(laps)
        env["BENCH_LAPS"] = laps
    time_bin = shutil.which("time") if gnu_time else None
    time_file = None
    full_cmd = list(cmd)
    if time_bin:
        fd, time_file = tempfile.mkstemp(suffix=".gnutime")
        os.close(fd)
        full_cmd = [time_bin, "-f", GNU_TIME_FORMAT, "-o", time_file] + full_cmd

    def preexec():
        os.setpgrp()
        if cpu is not None:
            os.sched_setaffinity(0, {cpu})

    watch = sorted(set(siblings(cpu))) if cpu is not None else []
    ticks0 = cpu_ticks(watch) if watch else {}
    load0 = os.getloadavg()
    real0 = time.time_ns()
    mono0 = time.monotonic_ns()
    proc = subprocess.Popen(full_cmd, env=env, cwd=cwd,
                            preexec_fn=preexec)
    sampler = Sampler(proc.pid, interval, cpu if cpu is not None else 0)
    if sample:
        sampler.start()
    timed_out = threading.Event()

    def kill():
        timed_out.set()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass

    timer = threading.Timer(timeout, kill) if timeout else None
    if timer:
        timer.start()
    _, status, ru = os.wait4(proc.pid, 0)
    mono1 = time.monotonic_ns()
    real1 = time.time_ns()
    proc.returncode = os.waitstatus_to_exitcode(status)
    if timer:
        timer.cancel()
    if sample:
        sampler.stop.set()
        sampler.join()
    ticks1 = cpu_ticks(watch) if watch else {}
    load1 = os.getloadavg()

    user, system = ru.ru_utime, ru.ru_stime
    result = {
        "cmd": list(cmd),
        "exit_code": proc.returncode,
        "timed_out": timed_out.is_set(),
        "cpu": cpu,
        "wall_s": (mono1 - mono0) / 1e9,
        "wall_realtime_s": (real1 - real0) / 1e9,
        "start_realtime_ns": real0,
        "end_realtime_ns": real1,
        "user_s": user,
        "sys_s": system,
        "cpu_s": user + system,
        "cpu_util": (user + system) / ((mono1 - mono0) / 1e9),
        "maxrss_kb": ru.ru_maxrss,
        "majflt": ru.ru_majflt,
        "minflt": ru.ru_minflt,
        "nvcsw": ru.ru_nvcsw,
        "nivcsw": ru.ru_nivcsw,
        "inblock": ru.ru_inblock,
        "oublock": ru.ru_oublock,
        "loadavg_before": load0,
        "loadavg_after": load1,
        "gnu_time": read_gnu_time(time_file) if time_file else None,
        "laps": read_laps(laps),
    }
    if sample:
        f = sampler.freqs
        result.update({
            "sampler_n": sampler.n,
            "sampler_interval_s": interval,
            "tree_peak_rss_kb": sampler.peak_kb,
            "tree_peak_procs": sampler.peak_procs,
            "rchar": sampler.rchar,
            "wchar": sampler.wchar,
            "freq_mhz_mean": sum(f) / len(f) if f else None,
            "freq_mhz_min": min(f) if f else None,
            "freq_mhz_max": max(f) if f else None,
            "rss_series": sampler.downsampled(),
        })
    if watch:
        # Busy time of the pinned core and its hyper-thread sibling that is
        # not ours: other users' work competing for the same physical core.
        busy = sum(ticks1[c][0] - ticks0[c][0] for c in watch) / CLK_TCK
        result["core_busy_s"] = busy
        result["foreign_busy_s"] = max(0.0, busy - (user + system))
        result["watched_cpus"] = watch
    if time_file and os.path.exists(time_file):
        os.remove(time_file)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cpu", type=int, help="CPU to pin the command to")
    ap.add_argument("--self-cpu", type=int,
                    help="CPU to pin this process (the sampler) to")
    ap.add_argument("--laps", help="lap file path (passed as BENCH_LAPS)")
    ap.add_argument("--interval", type=float, default=0.01)
    ap.add_argument("--timeout", type=float)
    ap.add_argument("--no-gnu-time", action="store_true")
    ap.add_argument("--no-sampler", action="store_true")
    ap.add_argument("--out", required=True, help="result JSON")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        ap.error("no command")
    if a.self_cpu is not None:
        os.sched_setaffinity(0, {a.self_cpu})
    res = measure(cmd, cpu=a.cpu, laps=a.laps, interval=a.interval,
                  timeout=a.timeout, gnu_time=not a.no_gnu_time,
                  sample=not a.no_sampler)
    with open(a.out, "w") as fh:
        json.dump(res, fh)
    return 0


if __name__ == "__main__":
    sys.exit(main())
