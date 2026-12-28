#!/usr/bin/env python3
"""Send the validated Cluster watch snapshot to the site named by --url. One run per timer firing.

There is no default URL. The Bearer token is read from a private file and never printed.
Exit codes: 0 sent or nothing new, 1 not delivered (try again next run), 2 refused before
sending (bad setup, invalid snapshot, version mismatch or stop marker), 3 the site rejected the request,
4 token fault (a 403, or 401 answers lasting REFUSED_FOR seconds; a stop marker is written), 5 stale (the last successful send is older than
three publish intervals, so the unit shows as failed; a run that already failed keeps its own code).
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import public_feed as feed  # noqa: E402  (the producer's own validator)
import feed_freshness  # noqa: E402

OK, UNDELIVERED, REFUSED, REJECTED, TOKEN, STALE = 0, 1, 2, 3, 4, 5
DEFAULT_OUTBOX = HERE.parent / "local" / "cluster-watch" / "cluster-watch.json"
DEFAULT_TOKEN = Path("~/.config/marscom-cluster/token")
STATE_NAME = "publish-state.json"
STATE_NAME_V2 = "publish-state-v2.json"  # v2 has its own state, so its seqs never settle v1's
STATE_NAME_V3 = "publish-state-v3.json"  # and v3 has its own, for the same reason
STATE_NAME_V4 = "publish-state-v4.json"  # and so has v4
STATE_NAME_V5 = "publish-state-v5.json"  # and so has v5
STATE_NAME_V6 = "publish-state-v6.json"  # and so has v6
STATE_NAME_V7 = "publish-state-v7.json"  # and so has v7
STATES = {2: STATE_NAME_V2, 3: STATE_NAME_V3, 4: STATE_NAME_V4, 5: STATE_NAME_V5, 6: STATE_NAME_V6, 7: STATE_NAME_V7}
DELAYS = (15, 30, 60)
TIMEOUT = 10
REASON_MAX = 120
# The site answers 401 to a good token while its login service starts, as it does after a reboot. So a 401
# is tried again by the next run, one request a run, and is a token fault only once it has lasted this long.
REFUSED_FOR = 30 * 60
REFUSED_GAP = 10 * 60  # 401s further apart than this are separate refusals (the site or this host was down)
KEEP_REJECTED = 16
LOOPBACK = ("127.0.0.1", "::1", "localhost")


class Refused(Exception):
    """A setup fault. The message never holds the token."""


def log(message):
    print("cluster-publish: " + message, file=sys.stderr, flush=True)


def read_token(path):
    path = Path(path).expanduser()
    try:
        folder = os.stat(path.parent)
        info = os.lstat(path)
    except OSError:
        raise Refused("token file is missing or unreadable") from None
    me = os.geteuid()
    if not stat.S_ISDIR(folder.st_mode) or stat.S_IMODE(folder.st_mode) != 0o700 or folder.st_uid != me:
        raise Refused("token directory must be mode 0700 and owned by this user")
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid != me:
        raise Refused("token file must be a regular file, mode 0600, owned by this user")
    try:
        text = path.read_bytes()[:1025].decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        raise Refused("token file is unreadable or not plain text") from None
    if not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,512}", text):
        raise Refused("token file does not hold one token")
    return text


def read_snapshot(path, now):
    """The file's exact bytes and the decoded snapshot, or None when absent or invalid."""
    try:
        with open(path, "rb") as stream:
            body = stream.read(feed.MAX_BYTES_V7 + 1)
        return body, feed.decode_any(body, now)  # v1 to v7, by the version the file claims
    except (OSError, ValueError):
        return None


def claimed_version(path):
    """The version a snapshot file claims, or None. Only picks the default state file."""
    try:
        with open(path, "rb") as stream:
            return feed.version_of(stream.read(feed.MAX_BYTES_V7 + 1))
    except OSError:
        return None


VERSION_SETTING = "CLUSTER_FEED_VERSION"  # the unit's one setting (systemd/cluster-watch-publish.service.in)


def mismatch(outbox, doc, now, setting=None):
    """Why the file about to be sent is not the version being exported, or None.

    The export and the send are separate commands. Naming different versions, they leave an old file
    being offered for ever while the new one is never sent, and the page freezes. Three checks: the
    file's name against its content; the unit's setting, when set, against the content; and no other
    version's file beside it that is newer by more than the stale limit.
    """
    version = doc["version"]
    named = {name: number for number, name in feed.FILES.items()}.get(outbox.name)
    if named is not None and named != version:
        return "%s holds a version %d snapshot, not version %d" % (outbox.name, version, named)
    if setting is not None and setting != str(version):
        return "%s is %r but the file to send, %s, is version %d" % (VERSION_SETTING, setting[:16], outbox.name, version)
    if named is None:
        return None
    for number, name in sorted(feed.FILES.items()):
        other = None if number == version else read_snapshot(outbox.parent / name, now)
        if other is not None and other[1]["version"] == number and other[1]["seq"] - doc["seq"] > feed_freshness.STALE_AFTER:
            return ("%s is newer than %s by %d s: version %d is being exported and version %d sent"
                    % (name, outbox.name, other[1]["seq"] - doc["seq"], number, version))
    return None


class State:
    def __init__(self, path):
        self.path = Path(path)
        self.stop = self.path.with_name(self.path.name + ".stop")
        self.refused = self.path.with_name(self.path.name + ".refused")
        self.acked, self.rejected = 0, []
        try:
            data = json.loads(self.path.read_text())
            if type(data["acked"]) is int and all(type(s) is int for s in data["rejected"]):
                self.acked, self.rejected = data["acked"], list(data["rejected"])[-KEEP_REJECTED:]
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def seen(self, seq):
        return seq <= self.acked or seq in self.rejected

    def save(self):
        text = json.dumps({"acked": self.acked, "rejected": self.rejected[-KEEP_REJECTED:]})
        scratch = tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False)
        try:
            with scratch:
                scratch.write(text)
                scratch.flush()
                os.fsync(scratch.fileno())
            os.chmod(scratch.name, 0o600)
            os.replace(scratch.name, self.path)
        finally:
            Path(scratch.name).unlink(missing_ok=True)

    def ack(self, seq):
        self.acked = max(self.acked, seq)
        self.save()

    def reject(self, seq):
        if seq not in self.rejected:
            self.rejected.append(seq)
        self.save()

    def refused_for(self, now):
        """Note a 401 at `now`. Returns the seconds since the first 401 of this unbroken refusal."""
        now = int(now)
        try:
            data = json.loads(self.refused.read_text())
            first, last = data["first"], data["last"]
            if type(first) is not int or type(last) is not int or not first <= last <= now or now - last > REFUSED_GAP:
                first = now
        except (OSError, ValueError, KeyError, TypeError):
            first = now
        feed_freshness.write(self.refused, dict(first=first, last=now))
        return now - first

    def token_known(self):
        """The site got past the token check, or a person has to act: the next 401 starts a new refusal."""
        self.refused.unlink(missing_ok=True)

    def halt(self, status):
        fd = os.open(self.stop, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write("Token fault: the site answered %d. Fix the token, then remove this file.\n" % status)
        self.token_known()


def reason(raw):
    text = raw.decode("utf-8", "replace")
    text = re.sub(r"[^\x20-\x7e]", "?", text)
    return text[:REASON_MAX]


def post(url, token, body, timeout):
    """One POST. Returns (status, reason text), or (None, error class name) with no answer."""
    parts = urlsplit(url)
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    client = cls(parts.hostname, parts.port, timeout=timeout)
    try:
        client.request("POST", path, body=body, headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + token,
            "Content-Length": str(len(body))})
        response = client.getresponse()
        return response.status, reason(response.read(512))
    except (OSError, http.client.HTTPException) as error:
        return None, type(error).__name__
    finally:
        client.close()


def check_url(url):
    parts = urlsplit(url)
    try:
        parts.port
    except ValueError:
        raise Refused("the URL is not valid") from None
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise Refused("the URL must be http or https with a host and no credentials")
    if parts.scheme == "http" and parts.hostname not in LOOPBACK:
        raise Refused("plain http is only for loopback; use https")
    return parts.scheme + "://" + parts.netloc


def run(url, outbox, token_path, state_path=None, sleep=time.sleep, clock=time.time, timeout=TIMEOUT):
    """Send once, with the contract's retries, then check freshness. Returns the exit code.

    The last successful send is recorded beside the state file. When it is older than three publish
    intervals the run logs a STALE line and exits non-zero (5, unless it already failed), so systemd marks
    the unit failed. A run that finds nothing new is stale too once the snapshot stops advancing.
    """
    outbox = Path(outbox)
    state_path = Path(state_path or outbox.parent / STATES.get(claimed_version(outbox), STATE_NAME))
    fresh = feed_freshness.path_for(state_path)
    try:
        feed_freshness.note_start(fresh, clock())
    except OSError:
        pass  # a read-only folder must not stop a send
    code = _run(url, outbox, token_path, state_path, sleep, clock, timeout, fresh)
    info = feed_freshness.assess(fresh, clock())
    if info["stale"]:
        log("STALE last_sent=%s age=%ds seq=%s (limit %ds)" % (
            "never" if info["last_sent"] is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(info["last_sent"])),
            info["age_s"], info["last_seq"], feed_freshness.STALE_AFTER))
        if code == OK:
            code = STALE
    return code


def _run(url, outbox, token_path, state_path, sleep, clock, timeout, fresh):
    state = State(state_path)
    try:
        where = check_url(url)
        if state.stop.exists():
            raise Refused("stopped after a token fault: fix the token, then remove %s" % state.stop)
        token = read_token(token_path)
    except Refused as error:
        log("refused: %s" % error)
        return REFUSED
    current = read_snapshot(outbox, int(clock()))
    if current is None:
        log("refused: the outbox snapshot is missing or invalid; nothing sent")
        return REFUSED
    body, doc = current
    wrong = mismatch(outbox, doc, int(clock()), os.environ.get(VERSION_SETTING))
    if wrong:
        log("refused: version mismatch: %s. Nothing sent. Make the export and the send name one version." % wrong)
        return REFUSED
    if state.seen(doc["seq"]):
        log("nothing new: seq %d was already settled" % doc["seq"])
        return OK
    attempt = 0
    while True:
        seq = doc["seq"]
        status, text = post(url, token, body, timeout)
        if status in (200, 400, 409, 413):
            state.token_known()
        if status == 200:
            state.ack(seq)
            try:
                feed_freshness.record_sent(fresh, seq, clock())
            except OSError:
                log("could not record the send time")
            log("sent seq %d to %s" % (seq, where))
            return OK
        if status in (400, 413):
            state.reject(seq)
            log("site rejected seq %d with %d: %s" % (seq, status, text))
            return REJECTED
        if status == 409:
            state.reject(seq)
            log("site refused seq %d as out of order (409): %s" % (seq, text))
            return REJECTED
        if status == 401:
            lasted = state.refused_for(clock())
            if lasted < REFUSED_FOR:
                log("site refused the token (401) for seq %d: %s. Refused for %d s; the next run tries again, "
                    "until %d s" % (seq, text, lasted, REFUSED_FOR))
                return UNDELIVERED
        if status in (401, 403):
            state.halt(status)
            log("token fault (%d). Publishing is stopped. Fix the token and remove %s" % (status, state.stop))
            return TOKEN
        if status is not None and status != 429 and status < 500:
            log("unexpected answer %d for seq %d: %s. Check the URL." % (status, seq, text))
            return REJECTED
        log("no delivery of seq %d (%s)" % (seq, status if status else text))
        if attempt == len(DELAYS):
            log("giving up for this run; the next run continues")
            return UNDELIVERED
        sleep(DELAYS[attempt])
        attempt += 1
        newer = read_snapshot(outbox, int(clock()))
        if (newer is not None and newer[1]["seq"] > seq and not state.seen(newer[1]["seq"])
                and newer[1]["version"] == doc["version"]):
            body, doc = newer
            log("switching to newer seq %d" % doc["seq"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", required=True, help="full endpoint URL; there is no default")
    parser.add_argument("--outbox", type=Path, default=DEFAULT_OUTBOX, metavar="FILE",
                        help="snapshot file, version 1 to 7 (default local/cluster-watch/cluster-watch.json; "
                             "the others are cluster-watch-v2.json, -v3.json, -v4.json, -v5.json, -v6.json and -v7.json in the same directory)")
    parser.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN)
    parser.add_argument("--state", type=Path, default=None,
                        help="state file (default beside the snapshot: publish-state.json, "
                             "publish-state-v2.json for version 2, publish-state-v3.json for version 3, publish-state-v4.json for version 4, publish-state-v5.json for version 5, publish-state-v6.json for version 6, publish-state-v7.json for version 7)")
    args = parser.parse_args(argv)
    sys.exit(run(args.url, args.outbox, args.token_file, args.state))


if __name__ == "__main__":
    main()
