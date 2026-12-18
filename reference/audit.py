"""Read-only snapshot. Unknown evidence never counts as a pass."""
import json, platform, re, shlex, subprocess, time
from pathlib import Path

def read(path):
    try:
        return Path(path).read_text().strip('\0\n ')
    except OSError:
        return None

def query(command):
    try:
        return subprocess.check_output(shlex.split(command), stderr=subprocess.DEVNULL,
                                       timeout=6, text=True).strip()
    except (OSError, subprocess.SubprocessError):
        return None

def swap_devices(table):
    if not table or not table.startswith('Filename'):
        return None
    return '\n'.join(row.split()[0] for row in table.splitlines()[1:] if row.strip())


def snapshot():
    route = query('ip -o route show default') or ''
    match = re.search(r'\bdev (\S+)', route)
    nic = match[1] if match else None
    counters = {str(p):read(p) for p in Path('/sys/class/net').glob('*/queues/tx-*/tx_timeout')}
    log = query('dmesg')
    osinfo = dict(line.split('=',1) for line in (read('/etc/os-release') or '').splitlines() if '=' in line)
    mem = {line.split(':')[0]:int(line.split()[1]) for line in read('/proc/meminfo').splitlines()
           if line.startswith(('MemTotal:', 'MemAvailable:'))}
    d = dict(host=platform.node(), timestamp=time.time(), model=read('/proc/device-tree/model'),
             boot_id=read('/proc/sys/kernel/random/boot_id'), memory_KiB=mem,
             kernel=platform.release(), machine=platform.machine(), arch=query('dpkg --print-architecture'),
             bits=query('getconf LONG_BIT'), os=osinfo.get('VERSION_CODENAME','').strip('"'),
             root=query('findmnt -no SOURCE,FSTYPE /'), swap=swap_devices(read('/proc/swaps')),
             backing={p.parent.name:read(p) for p in Path('/sys/block').glob('zram*/backing_dev')},
             watchdog_seconds=read('/sys/class/watchdog/watchdog0/timeout'),
             zram_io=read('/sys/block/zram0/bd_stat'),
             boot_order=[s for s in (query('vcgencmd bootloader_config') or '').splitlines() if s.startswith('BOOT_ORDER=')],
             firmware=query('vcgencmd bootloader_version'), throttle=query('vcgencmd get_throttled'),
             temp=query('vcgencmd measure_temp'), frequency=query('vcgencmd measure_clock arm'),
             watchdog=query('systemctl show -p RuntimeWatchdogUSec --value'),
             watchdog_device=read('/sys/class/watchdog/watchdog0/identity'),
             watchdog_state=read('/sys/class/watchdog/watchdog0/state'),
             clock=query('timedatectl show -p NTPSynchronized --value') or query('chronyc tracking'), nic=nic, speed=read(f'/sys/class/net/{nic}/speed'),
             offloads=query(f'/usr/sbin/ethtool -k {nic}') if nic else None, tx_timeout=counters,
             kernel_alerts=None if log is None else [s for s in log.splitlines()
                 if re.search('NETDEV WATCHDOG|mmc.*(error|timeout)|out of memory',s,re.I)][-20:])
    checks = dict(model=bool(re.match(r'Raspberry Pi [45] Model B',d['model'] or '')),
                  arm64=(d['machine'],d['arch'],d['bits'])==('aarch64','arm64','64'),
                  trixie=d['os']=='trixie', clean_flags=d['throttle']=='throttled=0x0',
                  watchdog=d['watchdog']=='10s' and d['watchdog_state']=='active',
                  storage=d['swap']=='/dev/zram0' and d['backing'].get('zram0')=='none',
                  kernel_log=d['kernel_alerts']==[], counters=bool(counters) and None not in counters.values(),
                  clock_sync=d['clock']=='yes' or 'Normal' in (d['clock'] or ''))
    d['needs_review']=[k for k,v in checks.items() if not v]
    return d

if __name__=='__main__':
    print(json.dumps(snapshot(), sort_keys=True))
