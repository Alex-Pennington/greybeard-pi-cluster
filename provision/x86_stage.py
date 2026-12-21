"""Stage one registered x86 bundle on a host in one process. Run by x86_role.yml as the slot account.

    x86_stage.py check ROOT DIGEST ZIPSHA BINARIES
    x86_stage.py stage ROOT DIGEST ZIPSHA BINARIES ZIP MANIFEST

ROOT is the bundles/ staging directory (relative to the account's home when not absolute), DIGEST the
bundle's canonical manifest SHA-256, ZIPSHA the registry-pinned ZIP's SHA-256, BINARIES the JSON map of
pinned binary path to SHA-256 and MANIFEST the canonical manifest file the controller uploaded.

check prints "current" when ROOT/DIGEST.ok names this ZIP, manifest and pins and ROOT/DIGEST holds
exactly the manifest's files, every one hashing to its entry. Anything else prints "stale: WHY".

stage unpacks the ZIP into a temporary directory beside the destination, refuses unless the manifest
hashes to DIGEST and the ZIP holds exactly the manifest's files with the same hashes, then renames the
verified tree into place, writes ROOT/DIGEST.json and, last, the completion marker ROOT/DIGEST.ok. A
refusal exits 1 and leaves the earlier stage and marker as they were. It uses only the standard library.

The rules are those the launcher applies when it claims a slot (x86_slot.bundle_manifest, bundle_listing,
staged_bundle, copy_bundle) and those the controller applied building the manifest (x86_general.manifest):
plain path components, no link or special file, no file inside another file's path, the 0500/0400 mode
split with every pinned binary 0500 and hashing to its pin, and the file, total and count bounds. The
marker is only a hint to skip work: nothing that runs trusts it. Every slot still re-reads and re-verifies
each file against the manifest before it runs (x86_slot.copy_bundle), so a stage changed afterwards is
refused there.
"""
import hashlib
import hmac
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import zipfile

PART = re.compile(r"[A-Za-z0-9_+-][A-Za-z0-9._+-]{0,159}")      # x86_slot.PART
DIGEST = re.compile(r"[0-9a-f]{64}")
MODES = (0o500, 0o400)
EXECUTABLE, DATA = 0o500, 0o400
FILE_MAX, TOTAL_MAX, FILES_MAX, MANIFEST_MAX = 128 << 20, 512 << 20, 20000, 4 << 20
LEFTOVER = (".x-", ".old-", ".in-")   # Temporary trees and files this script made.
UPLOAD = ".up-"                        # What x86_role.yml uploads beside them; removed after a stage.


class Refused(Exception):
    pass


def refuse(why):
    raise Refused(why)


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def path_ok(path):
    return type(path) is str and 0 < len(path) <= 160 and all(PART.fullmatch(p) for p in path.split("/"))


def nested(paths):
    names = set(paths)
    for path in paths:
        parts = path.split("/")
        if any("/".join(parts[:i]) in names for i in range(1, len(parts))):
            return path
    return None


def parse_binaries(text):
    try:
        pins = json.loads(text)
    except ValueError:
        refuse("binaries are not JSON")
    if type(pins) is not dict or not all(path_ok(k) and type(v) is str and DIGEST.fullmatch(v)
                                         for k, v in pins.items()):
        refuse("binaries malformed")
    return pins


def read_manifest(raw, digest, pins):
    """The manifest's entries, refused unless raw hashes to digest, is canonical and well formed, and
    agrees with the pins: modes by binary or not, and each pinned binary present with its pinned hash."""
    if not DIGEST.fullmatch(digest) or len(raw) > MANIFEST_MAX:
        refuse("manifest digest or size")
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), digest):
        refuse("manifest differs from the approved digest")
    try:
        data = json.loads(raw)
        files = data["files"]
        ok = (set(data) == {"files"} and type(files) is list and 0 < len(files) <= FILES_MAX
              and canonical(data) == raw)
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        refuse("manifest malformed")
    paths = []
    for entry in files:
        if not (isinstance(entry, dict) and set(entry) == {"path", "mode", "sha256"} and path_ok(entry["path"])
                and type(entry["mode"]) is int and type(entry["sha256"]) is str
                and DIGEST.fullmatch(entry["sha256"])):
            refuse("manifest entry malformed")
        if entry["mode"] not in MODES:
            refuse("mode not allowed: " + entry["path"])
        if entry["mode"] != (EXECUTABLE if entry["path"] in pins else DATA):
            refuse("mode differs from the pins: " + entry["path"])
        paths.append(entry["path"])
    if paths != sorted(set(paths)):
        refuse("manifest not sorted or not unique")
    if nested(paths):
        refuse("file inside another file: " + nested(paths))
    by_path = {e["path"]: e for e in files}
    for path, pin in pins.items():
        if path not in by_path:
            refuse("pinned binary missing: " + path)
        if by_path[path]["sha256"] != pin:
            refuse("pinned binary differs from its pin: " + path)
    return files


def zip_blobs(archive, files):
    """{path: bytes} from the ZIP, refused unless it holds exactly the manifest's files and each hashes
    to its entry. Nothing is written. Links, directories, special files and bad names are refused."""
    wanted = {e["path"]: e["sha256"] for e in files}
    blobs, total = {}, 0
    with zipfile.ZipFile(archive) as z:
        infos = z.infolist()
        if not 0 < len(infos) <= FILES_MAX:
            refuse("archive file count")
        for info in infos:
            name = info.filename
            if info.is_dir() or not path_ok(name):
                refuse("archive path " + name)
            if name in blobs:
                refuse("archive repeats " + name)
            kind = (info.external_attr >> 16) & 0o170000
            if kind not in (0, stat.S_IFREG):
                refuse("archive link or special member " + name)
            if name not in wanted:
                refuse("archive has a file the manifest does not list: " + name)
            if info.file_size > FILE_MAX:
                refuse("archive file oversize " + name)
            with z.open(info) as member:
                blob = member.read(FILE_MAX + 1)
            if len(blob) > FILE_MAX or len(blob) != info.file_size:
                refuse("archive file size " + name)
            total += len(blob)
            if total > TOTAL_MAX:
                refuse("archive oversize")
            if not hmac.compare_digest(hashlib.sha256(blob).hexdigest(), wanted[name]):
                refuse("archive file differs from the manifest: " + name)
            blobs[name] = blob
    missing = sorted(set(wanted) - set(blobs))
    if missing:
        refuse("archive lacks " + missing[0])
    return blobs


def tree_problem(top, files):
    """Why the tree at top is not exactly the manifest's files, or None. Reads without following a link."""
    wanted = {e["path"]: e["sha256"] for e in files}
    try:
        info = os.lstat(top)
    except OSError:
        return "not staged"
    if not stat.S_ISDIR(info.st_mode):
        return "not a directory"
    found = {}
    for where, dirs, names in os.walk(top, followlinks=False):
        for name in dirs + names:
            full = os.path.join(where, name)
            mode = os.lstat(full).st_mode
            if stat.S_ISLNK(mode):
                return "symlink " + os.path.relpath(full, top)
            if name in dirs:
                if not stat.S_ISDIR(mode):
                    return "special file " + os.path.relpath(full, top)
                continue
            if not stat.S_ISREG(mode):
                return "special file " + os.path.relpath(full, top)
            found[os.path.relpath(full, top)] = full
    if set(found) - set(wanted):
        return "extra file " + sorted(set(found) - set(wanted))[0]
    if set(wanted) - set(found):
        return "missing file " + sorted(set(wanted) - set(found))[0]
    for rel, full in sorted(found.items()):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        try:
            fd = os.open(full, flags)
        except OSError:
            return "unreadable " + rel
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return "special file " + rel
            h = hashlib.sha256()
            while True:
                chunk = os.read(fd, 1 << 20)
                if not chunk:
                    break
                h.update(chunk)
        finally:
            os.close(fd)
        if not hmac.compare_digest(h.hexdigest(), wanted[rel]):
            return "changed " + rel
    return None


def marker_text(digest, zipsha, pins):
    return json.dumps(dict(manifest=digest, zip=zipsha, pins=hashlib.sha256(canonical(pins)).hexdigest()),
                      sort_keys=True) + "\n"


def current(root, digest, zipsha, pins):
    """None when root holds a complete, untampered stage of this bundle; otherwise why not."""
    if not DIGEST.fullmatch(digest) or not DIGEST.fullmatch(zipsha):
        return "digest malformed"
    ok = os.path.join(root, digest + ".ok")
    try:
        with open(ok, "rb") as f:
            if f.read(4096) != marker_text(digest, zipsha, pins).encode():
                return "marker differs"
    except OSError:
        return "no marker"
    try:
        with open(os.path.join(root, digest + ".json"), "rb") as f:
            raw = f.read(MANIFEST_MAX + 1)
        files = read_manifest(raw, digest, pins)
    except (OSError, Refused) as error:
        return "manifest: " + str(error)
    return tree_problem(os.path.join(root, digest), files)


def write_tree(top, blobs):
    os.mkdir(top, 0o700)
    for rel in sorted(blobs):
        parent = top
        for part in rel.split("/")[:-1]:
            parent = os.path.join(parent, part)
            if not os.path.isdir(parent):
                os.mkdir(parent, 0o700)
        fd = os.open(os.path.join(top, rel), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600)
        try:
            view = memoryview(blobs[rel])
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)


def replace_file(path, data):
    fd, tmp = tempfile.mkstemp(prefix=".in-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def tidy(root):
    for name in os.listdir(root):
        if name.startswith(LEFTOVER):
            path = os.path.join(root, name)
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, ignore_errors=True)
            else:
                os.unlink(path)


def stage(root, digest, zipsha, pins, archive, manifest_path):
    if not DIGEST.fullmatch(zipsha):
        refuse("zip digest malformed")
    with open(manifest_path, "rb") as f:
        raw = f.read(MANIFEST_MAX + 1)
    files = read_manifest(raw, digest, pins)
    with open(archive, "rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    if not hmac.compare_digest(h.hexdigest(), zipsha):
        refuse("archive differs from the registry pin")
    blobs = zip_blobs(archive, files)      # Everything is checked before the first byte is written.
    os.makedirs(root, mode=0o700, exist_ok=True)
    tidy(root)
    temp = tempfile.mkdtemp(prefix=".x-", dir=root)
    os.rmdir(temp)
    try:
        write_tree(temp, blobs)
        problem = tree_problem(temp, files)
        if problem:
            refuse("unpacked tree: " + problem)
        dest = os.path.join(root, digest)
        old = None
        if os.path.lexists(dest):
            old = tempfile.mkdtemp(prefix=".old-", dir=root)
            os.rmdir(old)
            os.rename(dest, old)           # Only now, with the new tree verified.
        try:
            os.rename(temp, dest)
        except BaseException:
            if old:
                os.rename(old, dest)
            raise
        if old:
            shutil.rmtree(old, ignore_errors=True)
    finally:
        if os.path.lexists(temp):
            shutil.rmtree(temp, ignore_errors=True)
    replace_file(os.path.join(root, digest + ".json"), raw)
    replace_file(os.path.join(root, digest + ".ok"), marker_text(digest, zipsha, pins).encode())


def home_path(path):
    """A path the role names relative to the account's home, made absolute."""
    return path if os.path.isabs(path) or not path else os.path.join(os.path.expanduser("~"), path)


def main(argv):
    if len(argv) not in (6, 8) or argv[1] not in ("check", "stage") or (argv[1] == "check") != (len(argv) == 6):
        print("usage: x86_stage.py check ROOT DIGEST ZIPSHA BINARIES | stage ... ZIP MANIFEST", file=sys.stderr)
        return 2
    mode, root, digest, zipsha, binaries = argv[1:6]
    root, archive, manifest = (home_path(p) for p in (root, *(argv[6:8] if mode == "stage" else ("", ""))))
    try:
        pins = parse_binaries(binaries)
        if mode == "check":
            why = current(root, digest, zipsha, pins)
            print("current" if why is None else "stale: " + why)
            return 0
        try:
            stage(root, digest, zipsha, pins, archive, manifest)
        finally:
            for upload in argv[6:8]:       # The role's uploads, named .up-*, are not kept.
                if os.path.basename(upload).startswith(UPLOAD):
                    try:
                        os.unlink(upload)
                    except OSError:
                        pass
        print("staged")
        return 0
    except Refused as error:
        print("refused: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
