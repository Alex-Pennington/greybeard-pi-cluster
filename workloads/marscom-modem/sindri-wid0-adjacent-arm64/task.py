# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic paired WID 0 study. Inputs and outputs stay local to one task."""
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import zipfile

HERE = Path(__file__).resolve().parent
for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ[k] = "1"


def unpack_numpy(work):
    """The bundle's NumPy wheel, unpacked into the work directory without its tests, and put first on the path."""
    (wheel,) = sorted(HERE.glob("numpy-*.whl"))
    lib = work / "pylib"
    with zipfile.ZipFile(wheel) as z:
        for info in z.infolist():
            parts = info.filename.split("/")
            if not info.is_dir() and not (parts[0] == "numpy" and "tests" in parts[:-1]):
                z.extract(info, lib)
    sys.path.insert(0, str(lib))

def delay(n, start, sign):
    assert sign in (-1, 1)
    j = np.arange(n) - start
    rise = np.clip((j-2*128)/(24*128), 0., 1.)
    fall = np.clip((j-40*128)/(8*128), 0., 1.)
    return sign * 3.6 * (0.5-0.5*np.cos(np.pi*rise)) * (0.5+0.5*np.cos(np.pi*fall))


def fourier(x, d):
    """Evaluate the periodic analytic interpolant, with carrier rotation undone."""
    n = len(x)
    assert n % 2 == 0 and x.shape == d.shape
    spec = np.fft.rfft(x)
    spec[1:-1] *= 2
    omega = 2*np.pi*np.arange(len(spec))/n
    idx = np.flatnonzero(d)
    if not len(idx):
        return x.copy(), 0.
    k = np.rint(d[idx]).astype(int)
    r = d[idx]-k
    m = idx-k
    assert np.all((m >= 0) & (m < n)) and np.max(np.abs(r)) <= .5
    # Factor the integer shift out first. |(omega-carrier) r| < 1.
    # Taylor's integral remainder for an imaginary exponent is <= 1/19!
    # per unit coefficient. The Nyquist bin is the positive frequency.
    bound = np.abs(spec).sum()/n/math.factorial(19)
    assert bound < 1e-12
    term = spec.copy()
    z = np.zeros(len(m), dtype=complex)
    for p in range(19):
        z += r**p * np.fft.ifft(term, n=n)[m]
        term *= (-1j/(p+1))*(omega-CARRIER)
    z *= np.exp(1j*CARRIER*k)
    # Check against direct summation at edges, plateau and intermediate shifts.
    errors = []
    for a in np.linspace(0, len(idx)-1, 19, dtype=int):
        j = idx[a]
        angle = omega*(j-d[j])+CARRIER*d[j]
        errors.append(abs(z[a] - np.dot(spec, np.exp(1j*angle))/n))
    assert max(errors) < 1e-9
    y = x.copy()
    y[idx] = z.real
    return y, float(max(errors))


def invoke(name, *args):
    return subprocess.check_output([HERE/name, *args], text=True)


def receive(name, wave, truth, null):
    fields = invoke(name, wave).split()
    assert len(fields) in (5, 6)
    acq, wid, eom, end, blocks = map(int, fields[:5])
    payload = bytes.fromhex(fields[5]) if len(fields) == 6 else b""
    exact = (not null and acq and wid and end == 240 and payload == truth)
    return dict(acq=acq, wid=wid, eom=eom, end=end, blocks=blocks,
                length=len(payload), digest=sha256(payload).hexdigest(),
                status="M" if not eom else "E" if exact else "W")


def run(task, seed, dest, work):
    rng = np.random.default_rng(seed)
    bits = rng.integers(0, 2, 240, dtype=np.uint8)
    truth = np.packbits(bits).tobytes()
    (work/"bits").write_text("".join(map(str, bits)))
    invoke("stock", "tx", work/"bits", work/"direct")
    x = np.fromfile(work/"direct", dtype=np.float64)
    arm = task.split("-")[-1]
    if task != "smoke":
        power = np.mean(x[1920:-1920]**2)
        noise = rng.normal(0, np.sqrt(power*10**1.2), len(x))
        base = x+.55*np.r_[np.zeros(10), x[:-10]]
        if arm in ("neg", "pos"):
            start = len(x)-1920-6*5120
            base = fourier(base, delay(len(x), start, 1 if arm == "pos" else -1))[0]
        x = noise if arm == "null" else base+noise
    wave = work/"wave"
    x.tofile(wave)
    digest = sha256(wave.read_bytes()).hexdigest()
    result = dict(task=task, seed=seed, wave=digest, truth=sha256(truth).hexdigest())
    for name in (("stock", "adjacent") if seed % 2 else ("adjacent", "stock")):
        result[name] = receive(name, wave, truth, arm == "null")
        assert sha256(wave.read_bytes()).hexdigest() == digest
    (dest/"result.json").write_text(json.dumps(result, sort_keys=True)+"\n")


if __name__ == "__main__":
    task, seed, dest, work = sys.argv[1:]
    unpack_numpy(Path(work))
    import numpy as np
    CARRIER = 2*np.pi*1800/9600
    run(task, int(seed), Path(dest), Path(work))
