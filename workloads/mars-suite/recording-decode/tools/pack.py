#!/usr/bin/env python3
"""Pack segments and a decoder bundle into restricted jobs for the cluster and print every command. Standard library.

    python3 -B pack.py arm64|x86 CUT_DIR DECODER.zip OUT --decoder-sha256 HEX [--first-job N] [--commit HEX]

CUT_DIR is what cut.py wrote; CUT_DIR/arm64.txt or x86.txt names the segments. DECODER.zip is the reviewed bundle of
workloads/mars-suite/recording-decode for that node type, HEX the bundle hash in its job.yaml. OUT gets one folder per
job: job.yaml, bundle.zip and COMMANDS.txt. Segments that do not fit one bundle go into several jobs.

THE BUNDLES HOLD THE RECORDINGS. Never upload one, never build one in CI, never add one to Git.
Exit 0: every segment is in a job. 1: nothing was written.
"""
import argparse, hashlib, importlib.util, json, os, re, subprocess, sys, wave, zipfile, zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import limits
from limits import MIB

REPOSITORY = "https://github.com/Alex-Pennington/greybeard-pi-cluster"
JOB = "recording-segments-%s-%d"             # the pull request's line for ci_bundle.REFUSE covers 1 to 99
STAMP = (2020, 1, 1, 0, 0, 0)
NEEDED = ("decode_task.py", "demo_task.py", "record.py", "modes.py", "timing_task.py", "modem_commit.txt",
          "build/bM/bin/m110_lan", "build/bM/bin/m110d_rx", "build/dsp/appc_rx")
SMOKE = {"serial": "600S", "appc": "3200S", "appd": "D3S"}
SMOKE_SEED, SMOKE_MIB = 1, 170               # demo_task.py on 20 s signals, with the signal generator

# A 1 GB board, MiB. The bundle and its unpacked copy both lie in memory beside the running task.
PI = dict(peak_ram_mib=448, min_available_mib=675)      # as ../../receiver-timing
PI_HEALTH = 128                              # the worker stops a task when less is free (general_worker.healthy)
PI_FREE = PI["min_available_mib"] - PI_HEALTH
X86_TOTAL = 512 * MIB                        # unpacked bundle (provision/x86_stage.py TOTAL_MAX, general_job.stage)
SCRATCH_MIB = 64


class Bad(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Bad(why)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def deflated(data):
    c = zlib.compressobj(6, zlib.DEFLATED, -15)
    return len(c.compress(data)) + len(c.flush())


def read_segments(cut_dir, node):
    """The listed segments, each checked: format, limit, and nothing in the description beyond the fixed keys."""
    out = []
    for line in (cut_dir / (node + ".txt")).read_text().splitlines():
        name = line.split()[0] if line.split() else ""
        need(re.fullmatch(r"seg-\d{6}", name), f"{node}.txt: {line!r} does not start with a segment name")
        path = cut_dir / "segments" / name
        meta = json.loads(path.with_suffix(".json").read_text())
        need(set(meta) == {"schema", "receiver", "mode", "known", "signal_s"} and meta["schema"] == "recording-segment/1",
             f"{name}.json is not a recording-segment/1 description")
        with wave.open(str(path.with_suffix(".wav"))) as w:
            need((w.getframerate(), w.getsampwidth(), w.getnchannels()) == (limits.RATE, 2, 1), f"{name}.wav is not 48 kHz 16-bit mono")
            seconds = w.getnframes() / limits.RATE
        size = path.with_suffix(".wav").stat().st_size
        need(size == 44 + w.getnframes() * 2, f"{name}.wav holds more than a header and samples")   # no notes in the file
        cls = limits.class_of(meta["receiver"], meta["mode"])
        need(seconds <= limits.longest_s(node, cls),
             f"{name} is {seconds / 60:.1f} min long, the limit of {cls} on {node} is {limits.longest_s(node, cls) / 60:.1f} min")
        out.append(dict(name=name, path=path, receiver=meta["receiver"], cls=cls, seconds=seconds, size=size,
                        packed=deflated(path.with_suffix(".wav").read_bytes()) if node == "arm64" else 0))
    need(out, f"{node}.txt names no segment")
    need(len({s["name"] for s in out}) == len(out), f"{node}.txt names a segment twice")
    return out


def read_decoder(path, pin, node):
    """{name: (bytes, mode)} and the pins of its programs. Only the reviewed bundle, for this node type, all static."""
    raw = Path(path).read_bytes()
    need(sha(raw) == pin, "the decoder bundle does not have the hash given: use the one its reviewed job.yaml pins")
    with zipfile.ZipFile(path) as z:
        files = {i.filename: (z.read(i), i.external_attr >> 16 & 0o777 or 0o644) for i in z.infolist()}
    missing = [n for n in NEEDED if n not in files]
    need(not missing, "the decoder bundle lacks " + ", ".join(missing))
    need(not any(n.startswith("segments/") for n in files), "the decoder bundle already holds segments")
    spec = importlib.util.spec_from_file_location("timing_bundle", HERE.parents[1] / "receiver-timing" / "make_bundle.py")
    shared = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shared)
    pins, machine = {}, {"arm64": 183, "x86": 62}[node]
    for name, (data, _) in files.items():
        if name.startswith("build/") and data[:4] == b"\x7fELF":
            need(shared.static_elf(data, name) == machine, f"{name} is not for {node}")
            pins[name] = sha(data)
    need(all(n in pins for n in NEEDED if n.startswith("build/")), "a receiver in the decoder bundle is not a program")
    files["verify_segment.py"] = ((HERE / "verify_segment.py").read_bytes(), 0o644)
    return files, pins, len(raw), sum(len(d) for d, _ in files.values())


def room(node, group, decoder_zip, decoder_size):
    """MiB left when these segments share a bundle; below 0 it does not fit."""
    audio = sum(s["size"] for s in group)
    if node == "x86":
        return (X86_TOTAL - decoder_size - audio) / MIB
    held = (decoder_zip + decoder_size + audio + sum(s["packed"] for s in group)) / MIB
    return PI_FREE - held - max(SMOKE_MIB, *(limits.task_mib(s["cls"], s["seconds"]) for s in group))


def split(node, segments, decoder_zip, decoder_size):
    """Groups of segments, one per job. The tasks that need most memory come first, so they share a bundle."""
    groups = []
    for s in sorted(segments, key=lambda s: (-limits.task_mib(s["cls"], s["seconds"]), s["name"])):
        need(room(node, [s], decoder_zip, decoder_size) >= 0,
             f"{s['name']} ({s['seconds'] / 60:.1f} min) does not fit {node} even alone beside the decoder, by "
             f"{-room(node, [s], decoder_zip, decoder_size):.0f} MiB" + (". Move its line to x86.txt" if node == "arm64" else ""))
        fit = next((g for g in groups if room(node, g + [s], decoder_zip, decoder_size) >= 0), None)
        if fit is None:
            groups.append([s])
        else:
            fit.append(s)
    return [sorted(g, key=lambda s: s["name"]) for g in groups]


def write_zip(path, files, group):
    sources = {n: (lambda d=d: d, m) for n, (d, m) in files.items()}
    for s in group:
        for ext in (".wav", ".json"):
            sources[f"segments/{s['name']}{ext}"] = (s["path"].with_suffix(ext).read_bytes, 0o644)
    entries = []                             # what provision/x86_general.manifest makes of the ZIP
    with zipfile.ZipFile(path, "w") as z:
        for name in sorted(sources):
            read, mode = sources[name]
            info, data = zipfile.ZipInfo(name, STAMP), read()
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, mode << 16
            z.writestr(info, data, compresslevel=6)
            entries.append((name, sha(data)))
    return entries


def manifest_digest(entries, pins):
    """The folder name of this bundle on the x86 hosts (provision/x86_general.manifest), to delete it by."""
    files = [dict(path=n, mode=0o500 if n in pins else 0o400, sha256=h) for n, h in entries]
    return sha(json.dumps(dict(files=files), sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode())


def needs(node, seconds, cls):
    """peak_ram_mib and timeout_seconds of one task."""
    projected = limits.projected_s(node, cls, seconds)
    timeout = min(limits.HOUR, max(600, limits.up(2 * projected, 60)))
    resident = limits.task_mib(cls, seconds)
    if node == "arm64":
        need(1.1 * resident < PI["peak_ram_mib"], f"a task of {resident:.0f} MiB does not fit a board")
        return PI["peak_ram_mib"], timeout
    # A slot also caps the address space of one process at this + 256. The receivers took up to 260 MiB beyond what
    # they held (../../receiver-timing/evidence.tsv).
    space = 1.25 * (limits.receiver_mib(cls, seconds) + 260) - 256
    return max(448, limits.up(max(1.25 * resident, space), 64)), timeout


def job_file(node, name, group, bundle_sha, pins, commit, decoder_pin):
    first = min((s["receiver"] for s in group), key=list(SMOKE).index)
    smoke = "smoke/" + SMOKE[first]
    tasks, worst = [], [PI["peak_ram_mib"], 1200]
    rows = [(smoke, "smoke", SMOKE_SEED, SMOKE[first], first == "serial", tuple(worst))]
    rows += [("seg/" + s["name"][4:], "segment", int(s["name"][4:]), "none", s["receiver"] == "serial",
              needs(node, s["seconds"], s["cls"])) for s in group]
    for ident, kind, seed, mode, serial, (peak, timeout) in rows:
        task = dict(id=ident, group=kind, seed=seed, params=dict(mode=mode))
        if serial:
            task["network"] = "loopback"     # m110_lan hands its bits over on a socket
        if node == "x86":
            task["resources"] = dict(peak_ram_mib=peak, timeout_seconds=timeout, scratch_mib=SCRATCH_MIB)
        worst = [max(worst[0], peak), max(worst[1], timeout)]
        tasks.append(task)
    python = "/usr/bin/python3"
    machine = dict(arm64="arm64", x86="x86_64")[node]
    spec = dict(
        schema_version=2, project="mars-suite", job_name=name,
        source=dict(repository=REPOSITORY, git_commit=commit, working_directory="workloads/mars-suite/recording-decode"),
        bundle=dict(sha256=bundle_sha),
        build=dict(architecture=machine, binaries=pins,
                   command="RESTRICTED, built locally by tools/pack.py from the reviewed decoder bundle " + decoder_pin),
        target=dict(architecture=machine, os=dict(arm64="Raspberry Pi OS Lite 64-bit Trixie", x86="Ubuntu 24.04 LTS x86_64")[node],
                    dependencies=["those of the decoder bundle"]),
        tasks=tasks,
        commands=dict(
            smoke=dict(argv=[python, "-I", "demo_task.py", "--task-id", "{task_id}", "--mode", "{param.mode}", "--seed", "{seed}",
                             "--attempt-dir", "{attempt_dir}", "--work-dir", "{work_dir}"], exit_codes=[0]),
            segment=dict(argv=[python, "-I", "decode_task.py", "--segment", "segments/seg-{seed}.wav", "--task-id", "{task_id}",
                               "--out", "{attempt_dir}/decode.txt", "--work-dir", "{work_dir}/decode"], exit_codes=[0])),
        smoke=dict(task=smoke, boards=1, expect_exit=0),
        verifier=dict(argv=[python, "-I", "verify_segment.py", "--group", "{group}", "--task-id", "{task_id}", "--seed", "{seed}",
                            "--mode", "{param.mode}", "--attempt-dir", "{attempt_dir}", "--exit", "{exit}"],
                      accept_exit=[0], timeout_seconds=120, memory_mib=256),
        resources=dict(cpus=1, peak_ram_mib=worst[0], timeout_seconds=worst[1], scratch_mib=SCRATCH_MIB, output_mib=4,
                       min_available_mib=PI["min_available_mib"] if node == "arm64" else 640),
        outputs=["decode.txt  (the record of one segment; smoke: clean.txt, noisy.txt, demo.json)"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))
    if node == "x86":
        spec["build"]["static_only"] = True
    for task in tasks[1:]:                   # the segment's number with its zeros, which an integer seed loses
        task["params"]["segment"] = "seg-" + task["id"][4:]
    spec["commands"]["segment"]["argv"][4] = "segments/{param.segment}.wav"
    return ("# RESTRICTED: the bundle holds private recordings. Review manifest, never a shell script. Written by\n"
            "# recording-decode/tools/pack.py; JSON, which is YAML too. Memory limits follow tools/limits.py: receivers\n"
            "# measured at 37 to 634 MiB on hosted runners (receiver-timing/README.md), never on the cluster's own nodes.\n"
            + json.dumps(spec, indent=1) + "\n")


COMMANDS = r"""# {name}: {count} segments. For the cluster agent, in the live checkout on the controller. Read each line first.
# OUT is this folder. The bundle holds the recordings: it goes nowhere but where these lines put it.
OUT={out}

# 1. Stage. ci_bundle.REFUSE must already cover {name} (tools/README.md).
./fleet autoqueue hold
mkdir workloads/{full} && cp "$OUT/job.yaml" workloads/{full}/
python3 -B provision/general_job.py check workloads/{full}/job.yaml
#    Review job.yaml, then register its pin {pin}:
python3 -c 'import json,sys; p="provision/registry.json"; r=json.load(open(p)); r[sys.argv[1]]=sys.argv[2]; open(p,"w").write(json.dumps(r,indent=2,sort_keys=True)+"\n")' {full} {pin}
python3 -B provision/general_job.py stage {full} "$OUT/bundle.zip"

# 2. Run. Keep the request ID that enqueue prints.
./fleet enqueue --workload {full}
./fleet result --job REQUEST_ID          # until it is completed

# 3. Keep the results: one text record per segment, no audio.
mkdir -p "$OUT/results"
for z in local/controller/jobs/REQUEST_ID-*/accepted/*.zip; do python3 -I -c 'import sys,zipfile
z=zipfile.ZipFile(sys.argv[1]); n="attempt/decode.txt"
if n in z.namelist(): t=z.read(n).decode(); open(sys.argv[2]+"/"+t.split("\nsegment ")[1].split("\n")[0]+".txt","w").write(t)' "$z" "$OUT/results"; done

# 4. Delete, after the request has ENDED (completed, failed or interrupted: `./fleet jobs`) and the results are read.
#    Unregister and remove the stored ZIP first: while both are there, the controller unpacks and sends it again.
python3 -c 'import json,sys; p="provision/registry.json"; r=json.load(open(p)); r.pop(sys.argv[1]); open(p,"w").write(json.dumps(r,indent=2,sort_keys=True)+"\n")' {full}
rm -r workloads/{full} local/controller/workloads/general/{full}
if [ -d /var/lib/greybeard-verify/stage/{stage} ]; then chmod -R u+w /var/lib/greybeard-verify/stage/{stage} && rm -r /var/lib/greybeard-verify/stage/{stage}; fi
{delete}
./fleet autoqueue resume
#    What must print nothing now:
ls -d local/controller/workloads/general/{full} /var/lib/greybeard-verify/stage/{stage} {check} 2>/dev/null
#    Last, on this machine: rm -r "$OUT/bundle.zip", and the cut folder and the recording when they are no longer needed.
"""
DELETE_PI = """#    The boards: the runner removes the bundle from a board's memory when the request ends. A board that was lost
#    then keeps its copy until it is cleaned or restarted: read `unconfirmed_cleanup` in this summary, 0 is good.
grep -ho '"unconfirmed_cleanup": *[^,}]*' local/controller/jobs/REQUEST_ID-*/summary.json"""
DELETE_X86 = """rm -r local/controller/x86/bundles/{digest} local/controller/x86/bundles/{digest}.json
#    Every enabled x86 host has a copy on its disk. A host that is off or disabled now keeps it: repeat this for it later.
for f in {digest} {digest}.json {digest}.ok .up-{digest}.zip .up-{digest}.json; do ANSIBLE_CONFIG=provision/ansible.cfg ANSIBLE_HOST_KEY_CHECKING=True \\
  local/controller/venv/bin/ansible x86 -i provision/x86_inventory.py -m ansible.builtin.file -a "path=.local/lib/greybeard-x86/bundles/$f state=absent"; done
#    The same bundle cannot run again before `./fleet x86 apply`: the hosts' receipts still list it as staged."""


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("node", choices=("arm64", "x86"))
    p.add_argument("cut_dir", type=Path)
    p.add_argument("decoder", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--decoder-sha256", required=True)
    p.add_argument("--first-job", type=int, default=1, help="number of the first job, when earlier ones still exist")
    p.add_argument("--commit", help="commit of this repository, default the checkout's")
    o = p.parse_args(argv)
    os.umask(0o077)
    try:
        commit = o.commit or subprocess.run(["git", "-C", str(HERE), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        need(re.fullmatch(r"[0-9a-f]{40}", commit), "--commit is a full commit")
        files, pins, zipped, size = read_decoder(o.decoder, o.decoder_sha256, o.node)
        segments = read_segments(o.cut_dir, o.node)
        groups = split(o.node, segments, zipped, size)
        need(1 <= o.first_job and o.first_job + len(groups) - 1 <= 99, "job numbers go from 1 to 99")
        o.out.mkdir(mode=0o700, parents=True, exist_ok=True)
        for number, group in enumerate(groups, o.first_job):
            name = JOB % (o.node, number)
            folder = o.out / name
            folder.mkdir()
            entries = write_zip(folder / "bundle.zip", files, group)
            raw = (folder / "bundle.zip").read_bytes()
            text = job_file(o.node, name, group, sha(raw), pins, commit, o.decoder_sha256)
            (folder / "job.yaml").write_text(text)
            digest = manifest_digest(entries, pins)
            commands = COMMANDS.format(
                name=name, full="mars-suite/" + name, count=len(group), out=folder.resolve(), pin=sha(text.encode()),
                stage="b" + sha(raw)[:31], delete=(DELETE_PI if o.node == "arm64" else DELETE_X86.format(digest=digest)),
                check="" if o.node == "arm64" else "local/controller/x86/bundles/" + digest)
            (folder / "COMMANDS.txt").write_text(commands)
            print(f"{name}: {len(group)} segments, {sum(s['seconds'] for s in group) / 60:.1f} min, ZIP {len(raw) / MIB:.0f} MiB, "
                  f"{room(o.node, group, zipped, size):.0f} MiB to spare on {o.node}\n\n{commands}")
    except (Bad, AssertionError, ValueError, OSError, KeyError, wave.Error, EOFError, zipfile.BadZipFile, subprocess.CalledProcessError) as e:
        print(f"FAILED: {type(e).__name__}: {e}" if not isinstance(e, Bad) else f"FAILED: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
