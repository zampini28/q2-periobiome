"""Parent holds A MiB while a child holds B MiB at the same time:
python family.py A B"""
import subprocess
import sys
import time

a, b = int(sys.argv[1]), int(sys.argv[2])
here = sys.argv[0].rsplit("/", 1)[0]
child = subprocess.Popen([sys.executable, here + "/alloc.py", str(b), "0.6"])
buf = bytearray(a * 1024 * 1024)
for i in range(0, len(buf), 4096):
    buf[i] = 1
child.wait()
time.sleep(0.05)
