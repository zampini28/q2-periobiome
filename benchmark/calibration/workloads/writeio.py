"""Writes N MiB to PATH with fsync, reads them back, then removes the
file: python writeio.py N PATH. Expected: wchar and rchar both N MiB above
the interpreter's own (N = 0)."""
import os
import sys
import time

n, path = int(sys.argv[1]), sys.argv[2]
block = b"x" * (1024 * 1024)
with open(path, "wb") as fh:
    for _ in range(n):
        fh.write(block)
    fh.flush()
    os.fsync(fh.fileno())
with open(path, "rb") as fh:
    while fh.read(1024 * 1024):
        pass
time.sleep(0.1)  # let the sampler read the final counters
os.remove(path)
