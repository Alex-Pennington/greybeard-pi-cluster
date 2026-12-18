"""Collect one private Pi snapshot over an existing trusted SSH connection."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
PROBE = HERE / "reference" / "audit.py"


def destination(value):
    if not re.fullmatch(r"(?:[A-Za-z_][A-Za-z0-9_.-]*@)?[A-Za-z0-9_][A-Za-z0-9_.-]*", value):
        raise argparse.ArgumentTypeError("Supply one SSH alias or [user@]hostname/IPv4")
    return value


def collect(host, *, identity=None, known_hosts=None):
    command = [
        "ssh", "-T", "-a", "-x", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
        "-oUpdateHostKeys=no", "-oClearAllForwardings=yes", "-oConnectTimeout=10",
        "-oPermitLocalCommand=no", "-oControlMaster=no", "-oControlPath=none",
        destination(host), "python3 -I -B -",
    ]
    if identity is not None or known_hosts is not None:
        if not identity or not known_hosts:
            raise ValueError("Provide both identity and known_hosts")
        command[1:1] = [
            "-F", "/dev/null", "-i", str(identity), "-oIdentitiesOnly=yes",
            "-oGlobalKnownHostsFile=/dev/null", "-oUserKnownHostsFile=" + str(known_hosts),
            "-oHostKeyAlgorithms=ssh-ed25519",
        ]
    result = subprocess.run(command, input=PROBE.read_bytes(), stdout=subprocess.PIPE,
                            timeout=110, check=True)
    data = json.loads(result.stdout)
    if not isinstance(data, dict) or not re.match(
            r"Raspberry Pi [45] Model B\b", str(data.get("model"))):
        raise ValueError("Expected Pi 4/5 Model B. Verify target and device-tree access.")
    if not isinstance(data.get("needs_review"), list) or not data.get("memory_KiB"):
        raise ValueError("Incomplete snapshot")
    return data


def save(data, folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_mode & 0o077:
        raise ValueError("Use a private local directory with permissions 0700")
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, prefix="audit-",
                                     suffix=".json", delete=False) as output:
        json.dump(data, output, indent=2, sort_keys=True)
        output.write("\n")
        return output.name


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=destination)
    parser.add_argument("--identity", type=Path)
    parser.add_argument("--known-hosts", type=Path)
    args = parser.parse_args()
    try:
        os.umask(0o077)
        snapshot = collect(args.target, identity=args.identity, known_hosts=args.known_hosts)
        print("Private snapshot:", save(snapshot, HERE / "local"))
        print("Review flags:", json.dumps(snapshot["needs_review"]))
        print("Collection only. Review the evidence before proposing changes.")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Audit stopped. {error}") from error
