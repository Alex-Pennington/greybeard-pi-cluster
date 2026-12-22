"""Apply the cluster's existing ARM64 guard only to the optional x86 profiler."""

import os
import sys

argv = sys.argv[1:]
if any(a.endswith("/m110_app_decode.cpp") for a in argv):
    argv.insert(1, "-D__builtin_ia32_rdtsc()=(__builtin_trap(),0U)")
os.execvp(argv[0], argv)
