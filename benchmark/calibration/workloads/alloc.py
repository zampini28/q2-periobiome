"""Allocates and touches N MiB, holds it, then exits: python alloc.py N [hold_s]"""
import sys
import time

n = int(sys.argv[1]) * 1024 * 1024
hold = float(sys.argv[2]) if len(sys.argv) > 2 else 0.3
buf = bytearray(n)
for i in range(0, n, 4096):  # bytearray() may map untouched zero pages
    buf[i] = 1
time.sleep(hold)
