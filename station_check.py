"""Run inside a temporary directory beside audit.py and pilot.py."""
import argparse
import contextlib, io, json, os, subprocess, sys, tempfile, time
from pathlib import Path
import audit, pilot
from ethernet import add_link_option, with_link


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def sample():
    temp = int(audit.read('/sys/class/thermal/thermal_zone0/temp')) / 1000
    flags = audit.query('vcgencmd get_throttled')
    mem = int(audit.read('/proc/meminfo').split('MemAvailable:')[1].split()[0])
    swap = sum(int(line.split()[3]) for line in audit.read('/proc/swaps').splitlines()[1:])
    require(temp < 75 and flags == 'throttled=0x0' and mem > 131072 and not swap,
            f'health limit temp={temp} flags={flags} available={mem} swap={swap}')
    return temp, mem


def status():
    net = Path('/sys/class/net/eth0')
    fields = ['rx_errors','tx_errors','rx_dropped','tx_dropped','rx_crc_errors']
    return dict(net={k:int((net/'statistics'/k).read_text()) for k in fields},
                carrier=int((net/'carrier_changes').read_text()),
                speed=int((net/'speed').read_text()), zram=audit.read('/sys/block/zram0/bd_stat'),
                watchdog=audit.read('/sys/class/watchdog/watchdog0/state'),
                ntp=audit.query('timedatectl show -p NTPSynchronized --value'),
                system=audit.query('systemctl is-system-running'),
                alerts=audit.snapshot()['kernel_alerts'])


def emit(**fields):
    print(json.dumps(fields), flush=True)


def parse_expected_mbps():
    parser = argparse.ArgumentParser()
    add_link_option(parser)
    return parser.parse_args().expected_mbps


def main():
    expected = parse_expected_mbps()
    require((audit.read('/proc/device-tree/model') or '').startswith('Raspberry Pi 4 Model B'), 'model')
    before = with_link(status(), expected)
    emit(start=before, health=sample())
    require(before['system']=='running', 'baseline')
    with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
        require(os.stat(tmp).st_dev == os.stat('/').st_dev, 'home not on root')
        file = Path(tmp)/'check'
        block = os.urandom(1024*1024)
        with file.open('xb') as f:
            for _ in range(8):
                f.write(block)
            f.flush()
            os.fsync(f.fileno())
            os.posix_fadvise(f.fileno(),0,0,os.POSIX_FADV_DONTNEED)
        require(file.read_bytes()==block*8, 'storage mismatch')
    emit(storage_MiB=8)
    baseline = None
    for workers in range(1,5):
        root = Path(f'run{workers}')
        pilot.main(['init',str(root)])
        samples = [sample()]
        start = time.monotonic()
        active = []
        todo = list(reversed(range(64)))
        try:
            while todo or active:
                require(time.monotonic()-start < 180, 'run timeout')
                for proc in active[:]:
                    if proc.poll() is not None:
                        require(proc.returncode==0, 'worker failed')
                        active.remove(proc)
                if time.monotonic()-start >= len(samples):
                    samples.append(sample())
                while todo and len(active)<workers:
                    active.append(subprocess.Popen([sys.executable,'-B','pilot.py','run',str(root),str(todo.pop())]))
                time.sleep(.025)
        finally:
            for proc in active:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
        elapsed = time.monotonic()-start
        samples.append(sample())
        with contextlib.redirect_stdout(io.StringIO()):
            pilot.main(['check',str(root)])
        rows = [json.loads((root/f'{i}.json').read_bytes()) for i in range(64)]
        require(all(r['flags']==['throttled=0x0']*2 for r in rows),'task flags')
        errors = [r['errors'] for r in rows]
        if baseline is None:
            baseline = errors
        require(errors==baseline, 'repeatability')
        retry = root/'12.json'
        original = retry.read_bytes()
        pilot.main(['run',str(root),'12'])
        require(original==retry.read_bytes(),'duplicate altered record')
        emit(workers=workers, seconds=round(elapsed,2), peak=max(s[0] for s in samples),
             min_available_KiB=min(s[1] for s in samples), max_worker_KiB=max(r['rss_KiB'] for r in rows),
             errors=[sum(errors[i:i+16]) for i in range(0,64,16)], samples=samples)
    emit(end=with_link(status(), expected), health=sample())


if __name__=='__main__':
    main()
