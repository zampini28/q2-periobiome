"""Burns S seconds of CPU in this process: python spin.py S"""
import sys
import time

end = time.process_time() + float(sys.argv[1])
x = 0
while time.process_time() < end:
    x += 1
