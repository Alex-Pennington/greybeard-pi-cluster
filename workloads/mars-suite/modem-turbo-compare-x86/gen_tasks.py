#!/usr/bin/env python3
"""Write tasks.tsv, the 142 tasks, from the modem's own run list. Standard library only.

Usage: python3 -I gen_tasks.py MODEM_SRC [OUT]     (default OUT: tasks.tsv beside this file)
MODEM_SRC is the tree at the NEW commit of builds.tsv. Each line that `.scratch-62/sweep/runs.py test` and `... short`
print is one task. The lines are parsed here, never run by a shell, and any line of another form is refused.
A bare rate in a `test` line means the row 110D-C-<rate>VL-poor (one.py's own rule); tasks.tsv names the row.
"""
import re, shlex, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HEADER = ("task", "set", "class", "build", "seed", "row", "offset_db", "seconds", "path",
          "mode", "channel", "snr_db", "trials", "bytes")
SHORT = re.compile(r"\$(OLD|NEW)/appc_sim --modes (\w+) --channels (\w+) --snr (\d+) --trials (\d+) --bytes (\d+) "
                   r"--threads 1 --seed (\d+) > \$OUT/(\w+)\.json")


def test_line(line):
    words = shlex.split(line)
    assert words[:2] == ["python3", ".scratch-62/sweep/one.py"] and len(words) == 9 and words[8] == "$OUT", line
    rate, seed, offset, seconds, build, label = words[2:8]
    assert re.fullmatch(r"\d{4}", rate) and build == "$" + label.upper() and label in ("old", "new"), line
    return dict(task=f"test/{rate}VL/s{seed}/{label}", set="test", build=label, seed=seed, offset_db=offset,
                seconds=seconds, path="file", row=f"110D-C-{rate}VL-poor", **{"class": f"{rate}VL"})


def short_line(line):
    m = SHORT.fullmatch(line)
    assert m, line
    who, mode, channel, snr, trials, nbytes, seed, out = m.groups()
    assert out == f"{mode}_{channel}_{who.lower()}", line
    return dict(task=f"short/{mode}-{channel}/s{seed}/{who.lower()}", set="short", build=who.lower(), seed=seed, mode=mode,
                channel=channel, snr_db=snr, trials=trials, bytes=nbytes, **{"class": f"{mode}-{channel}"})


def tasks(src):
    out = []
    for name, parse in (("test", test_line), ("short", short_line)):
        text = subprocess.check_output([sys.executable, "-I", "-B", str(Path(src) / ".scratch-62/sweep/runs.py"), name], text=True)
        out += [parse(l) for l in text.splitlines()]
    assert len({t["task"] for t in out}) == len(out)
    return out


def render(src):
    return "\t".join(HEADER) + "\n" + "".join("\t".join(t.get(k, "-") for k in HEADER) + "\n" for t in tasks(src))


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    out = Path(sys.argv[2]) if len(sys.argv) == 3 else HERE / "tasks.tsv"
    out.write_text(render(sys.argv[1]))
    print(f"wrote {out}")
