"""The two tests of the merge candidate that talk to themselves over 127.0.0.1."""
OUT_MAX = 100_000

# task id: (script, option before the program, program, further arguments, line the output holds once, PASS lines)
TESTS = {
    "unit/appa_lan_dte": ("appa_dte.py", "--server", "m110_lan", ["--work", "{work}/w"],
                          "125/125 Appendix A DTE checks passed", 125),
    "unit/appa_lan_110d": ("appa_110d.py", "--server", "m110_lan", ["--work", "{work}/w"],
                           "112/112 110D Appendix A LAN checks passed", 112),
}
