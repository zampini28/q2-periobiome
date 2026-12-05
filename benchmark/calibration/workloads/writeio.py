"""Writes N MiB to PATH with fsync, then removes it: python writeio.py N PATH"""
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
time.sleep(0.1)  # let the sampler read the final counters
os.remove(path)
