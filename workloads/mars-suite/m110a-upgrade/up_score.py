"""One outcome per observation. A receiver's behaviour is a result here, never an exception.

The study's own score.evaluate() does the byte-boundary scoring. It runs with the activation
markers set aside, because its marker rules raise on combinations a receiver can really produce
(the study's "inconsistent activation" tasks). The markers are read here instead, into an
attribution that records what the receiver said and never refuses it. When evaluate() refuses
the evidence for any other reason, the observation is kept as `unscored` with the reason. A
receiver that failed or timed out is kept as `failed`. Only the qualification task turns a wrong
result into an error.
"""

import re

from candidate import PROFILES
from upgrade import KAT, REPEAT, SHORT, require, sha

SCOPE = {"stock": (), "short": SHORT, "repeat": REPEAT, "cand": SHORT + REPEAT, "off": ("150L", "300L")}
MARK = re.compile(r"(\w+) (\d+) (\d+)")


def brief(text):
    return re.sub(r"[^ -~]", "?", str(text))[:160]


def attribution(p, arm, data):
    """What the opt-in trace says ran. `path` is how the bytes of this observation were decoded:
    live (turbo blocks as the audio arrived), file (a whole-record turbo decode on the recording
    receiver), fallback (the live receiver decoded the whole record at the end), none (no marker)
    or unexpected (a line this table does not know). `in_scope` is false when a marker names a
    mode the arm's technique does not act on, for example any short-mode marker on `off`."""
    markers = data.get("markers")
    if not isinstance(markers, dict):
        return dict(path="unexpected", modes=[], blocks=0, file_calls=0, in_scope=False, markers={})
    modes, blocks, files, known = set(), 0, 0, True
    for key, n in markers.items():
        m = MARK.fullmatch(str(key))
        if not m or m.group(1) not in ("file", "block") or type(n) is not int or n < 1:
            known = False
            continue
        kind, rate, frames = m.group(1), m.group(2), int(m.group(3))
        modes.add(rate + ("S" if frames in (30, 36) else "L"))
        if kind == "block":
            blocks += n
        else:
            files += n
    if not known:
        path = "unexpected"
    elif not markers:
        path = "none"
    elif p == "ML":
        path = "live" if blocks else "fallback"
    else:
        path = "file" if files else "unexpected"
    return dict(path=path, modes=sorted(modes), blocks=blocks, file_calls=files,
                in_scope=known and modes <= set(SCOPE[arm]), markers=dict(sorted(markers.items())))


def lag(data):
    """Samples read from the source and not yet fed to the decoder, at each block record of the
    live receiver's trace: first, last and largest. None without at least one record."""
    try:
        gaps = [int(read) - int(fed) for _, _, fed, read, *_ in data["blocks"]]
    except (KeyError, TypeError, ValueError):
        return None
    return dict(first=gaps[0], last=gaps[-1], max=max(gaps), records=len(gaps)) if gaps else None


def delivered(data, expected, row):
    """The least that can be said of evidence the study's scorer refused."""
    try:
        raw = b"".join(bytes.fromhex(m["data"]) for m in data["messages"])
        complete = any(m.get("complete") is True for m in data["messages"] if m["data"])
        accepted = any(m.get("accepted") is True and m.get("complete") is True for m in data["messages"])
    except (KeyError, TypeError, ValueError):
        return None
    positive = row["stimulus"] == "positive"
    return dict(bytes=len(raw), delivered_sha256=sha(raw), complete=complete, accepted=accepted,
                bytes_equal=(raw == expected) if positive else None)


def outcome(p, arm, data, expected, row, frames):
    """Deterministic in its arguments: the worker and the verifier must agree on every field."""
    import score

    out = dict(status="scored", reason=None, score=None, attribution=None, lag=None, delivered=None)
    if not isinstance(data, dict) or "failed" in data or "skipped" in data:
        key = "skipped" if isinstance(data, dict) and "skipped" in data else "failed"
        out.update(status=key, reason=brief(data.get(key) if isinstance(data, dict) else "no evidence"))
    else:
        own = p in PROFILES
        if own:
            out.update(attribution=attribution(p, arm, data), lag=lag(data) if p == "ML" else None)
        try:
            # `stock` here selects no marker rule; the arm is recorded beside the score.
            out["score"] = score.evaluate(p, "stock", dict(data, markers={}) if own else data,
                                          expected, dict(row, id="case"), frames)
        except Exception as error:   # refused evidence is an outcome of this observation
            out.update(status="unscored", reason=brief(f"{type(error).__name__}: {error}"),
                       delivered=delivered(data, expected, row))
    if row["id"] == KAT:
        s = out["score"]
        require(out["status"] == "scored" and s["payload_exact"] and s["mode"] == "2400S",
                f"known-answer {p}/{arm}: {out['status']} {out['reason']}")
        if p in ("ML", "KL", "BL"):
            clock = data["clock"]
            require(not clock["fallback"] and not clock["drops"] and clock["settled"], "live smoke failed")
        if p in PROFILES:
            a = out["attribution"]
            on = arm in ("short", "cand")
            require(a["path"] == (("live" if p == "ML" else "file") if on else "none")
                    and a["modes"] == (["2400S"] if on else []),
                    f"known-answer {p}/{arm}: trace says {a['path']} {a['modes']}")
    return out
