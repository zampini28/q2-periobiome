"""Known lap durations: sleep 0.2 s, spin 0.3 s CPU, sleep 0.1 s; then
N laps in a tight loop to measure the cost of one lap."""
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
time.sleep(0.2)
lap("slept")
end = time.process_time() + 0.3
while time.process_time() < end:
    pass
lap("spun")
time.sleep(0.1)
lap("slept2")
for i in range(int(sys.argv[1]) if len(sys.argv) > 1 else 1000):
    lap("loop")
lap("end")
