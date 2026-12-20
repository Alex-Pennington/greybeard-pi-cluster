"""Render a private, self-contained summary from a diagnostic station trace."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import sys

from endurance_evidence import assess


def elapsed(seconds):
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f'{h:02}:{m:02}:{s:02}'


def segments(rows):
    """One point per verified checkpoint interval, excluding the final duplicate."""
    for a, b in zip(rows, rows[1:]):
        duration = b['elapsed'] - a['elapsed']
        if duration:
            yield (b['elapsed'], b['temp_C'], b['available_KiB']/1024,
                   6.4*(b['batches']-a['batches'])/duration, b['rx_delta'])


def hourly(rows):
    """Keep whole checkpoints together, including the one that crosses each hour."""
    first = rows[0]
    boundary = 3600
    temps = []
    for r in rows[1:]:
        if r['elapsed'] == first['elapsed']:
            continue
        temps.append(r['temp_C'])
        if r['elapsed'] >= boundary or r is rows[-1]:
            n = r['batches'] - first['batches']
            rate = n * 6.4 / (r['elapsed']-first['elapsed'])
            yield (elapsed(r['elapsed']), n, rate, statistics.median(temps),
                   r['available_KiB']/1024, r['rx_delta']-first['rx_delta'])
            first, temps = r, []
            boundary += 3600


def render(raw, stopped=None):
    rows = [json.loads(line) for line in raw.splitlines()]
    if rows and rows[-1].get('phase') == 'failed':
        return ('<!doctype html><html lang="en"><meta charset="utf-8">'
                '<title>Failed endurance trial</title><h1>Trial stopped early</h1>'
                '<p>The final checkpoint recorded a failure. No 24-hour credit.</p>'
                '<p>See the private trace.jsonl for the guard and last measurements.</p></html>')
    stats = assess(rows, partial=True)
    sec = stats['seconds']
    if sec <= 0:
        raise ValueError('no completed batches')
    points = [[round(value, 4) for value in point] for point in segments(rows)]
    phase = stats['phase']
    title = {'running': 'In progress', 'review': 'Compute complete · network review required',
             'passed': 'Compute and original network checks passed'}[phase]
    if stats['backing']:
        title = 'Compute complete · review required' if phase == 'review' else title
    notice = ''
    if stopped is not None:
        marker, summary = stopped
        if (phase != 'running' or sec >= rows[0]['duration']
                or marker.get('operator_requested') is not True
                or marker.get('soak') != 'inactive'
                or summary.get('phase') != 'stopped_by_operator'
                or summary.get('source_verified') is not True
                or summary.get('sha256') != hashlib.sha256(raw).hexdigest()
                or summary.get('stop_time') != marker['confirmed']
                or not 0 <= marker['confirmed'] - rows[-1]['utc'] <= 125):
            raise ValueError('stop record and partial trace disagree')
        title = 'Stopped by operator · partial trial'
        notice = ('<p>Only complete checkpoints before the stop are counted. '
                  'The 24-hour requirement remains open.</p>')
    storage = ''
    if stats['paging_checked']:
        storage = (f"<p>Backing writes in 4 KiB units: {stats['writes_4KiB']}. "
                   "Kernel swap, out-of-memory kill and zram failure counters stayed unchanged.</p>")
    utc = datetime.datetime.fromtimestamp(rows[0]['start'], datetime.timezone.utc)
    table = ''.join(f'<tr><td>{t}</td><td>{n:,}</td><td>{speed:.3f}</td><td>{temp:.1f}</td>'
                    f'<td>{mem:.1f}</td><td>{drop}</td></tr>'
                    for t, n, speed, temp, mem, drop in hourly(rows))
    events = ''.join(f'<li>{n} between {elapsed(a)} and {elapsed(b)}</li>'
                     for a,b,n in stats['drops']) or '<li>No new drops observed</li>'
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Greybeard · endurance</title>
<style>
*{{box-sizing:border-box}}body{{background:#f4f6fa;color:#162d40;margin:0;font:16px system-ui}}
main{{max-width:1040px;margin:auto;padding:3vw}}section{{background:white;border-radius:12px;padding:20px;margin:18px 0}}
h1{{font-size:clamp(24px,3vw,34px);margin:.4em 0}}h2{{font-size:19px;margin:0 0 10px}}
p,li{{line-height:1.55}}header,footer{{font-size:13px;color:#456174;overflow-wrap:anywhere}}
b{{font-size:24px;display:block;line-height:1.4}}.metrics{{display:flex;gap:18px;flex-wrap:wrap;justify-content:space-between}}
select{{font:inherit;color:#163f55;background:white;padding:5px;max-width:100%}}
canvas{{height:255px;width:100%;display:block}}output{{display:block;min-height:3em;font-size:14px;color:#145a64}}
input{{width:100%;accent-color:#126671}}table{{width:100%;font-size:14px;border-collapse:collapse}}
th,td{{border-bottom:1px solid #d9e1e5;padding:.55em;text-align:right;font-variant-numeric:tabular-nums}}
td:first-child,th:first-child{{text-align:left}}.scroll{{overflow:auto}}small{{color:#456174}}
</style>
<main>
<header>GREYBEARD &nbsp; / &nbsp; SINGLE STATION &nbsp; / &nbsp; {utc:%Y-%m-%d %H:%M:%S} UTC start</header>
<h1>{title}</h1>
{notice}
<p>Four workers repeating a fixed set of 64 synthetic BPSK tasks. Target duration 24 hours.</p>
<section class="metrics">
<div>Elapsed<b>{elapsed(sec)}</b></div><div>Verified batches<b>{stats['batches']:,}</b></div>
<div>Peak °C<b>{stats['peak_C']:.1f}</b></div><div>Minimum available MiB<b>{stats['min_KiB']/1024:.1f}</b></div>
<div>New RX drops<b>{stats['rx_dropped']}</b></div></section>
<section><h2>Checkpoint history</h2>
<select id="which" aria-label="Metric"><option>Temperature (°C)</option><option>Available memory (MiB)</option>
<option>Repeated workload (Mbit/s)</option><option>Additional RX drops (cumulative)</option></select>
<canvas aria-label="Station metric by elapsed time" id="plot"></canvas>
<input type="range" id="pointer" aria-label="Checkpoint" min="0"><output id="reading" aria-live="polite"></output>
<small>Points are checkpoint readings. Peak temperature and minimum available memory include the more frequent health samples.</small>
</section>
<section><h2>Throughput and monitoring</h2>
<p>{stats['bits']:,} repeated synthetic bits at {stats['bits']/sec/1e6:.3f} Mbit/s.
{stats['samples']:,} health samples and {stats['checkpoints']:,} trace records.
Longest checkpoint gap {stats['max_gap']:.1f} seconds.</p>
<p>Each batch must reproduce the same 64 error counts. Replays measure endurance. They provide no new independent modem trials.</p>
{storage}<h2>Receive-drop intervals</h2><ul>{events}</ul>
<small>Times are relative to start. A receive drop alone cannot establish whether test traffic was lost.</small></section>
<section><h2>Hourly intervals</h2><div class="scroll"><table>
<thead><tr><th>End</th><th>Batches</th><th>Mbit/s</th><th>Median °C</th><th>End MiB available</th><th>RX drops</th></tr></thead>
<tbody>{table}</tbody></table></div><p><small>Each interval ends at the first checkpoint at or after the hour, or at the last available checkpoint.</small></p></section>
<footer>Trace SHA-256 &nbsp; {hashlib.sha256(raw).hexdigest()}</footer>
</main>
<script>
const points = {json.dumps(points, allow_nan=False)};
""" + SCRIPT


SCRIPT = r"""
const node=id=>document.getElementById(id), canvas=node('plot'), slider=node('pointer');
slider.max=points.length-1;
slider.value=points.length-1;
const fmt=t=>[Math.floor(t/3600),Math.floor(t/60)%60,Math.floor(t)%60].map(v=>String(v).padStart(2,'0')).join(':');
function draw(){
 const w=canvas.clientWidth,h=canvas.clientHeight,ratio=window.devicePixelRatio||1;
 canvas.width=w*ratio;canvas.height=h*ratio;
 const ctx=canvas.getContext('2d');ctx.scale(ratio,ratio);
 const m=node('which').selectedIndex+1,v=points.map(p=>p[m]),end=points[points.length-1][0];
 const min=m===4?0:Math.floor(Math.min(...v)),max=Math.max(min+1,Math.ceil(Math.max(...v)));
 const x=t=>48+(w-62)*t/end,y=a=>h-32-(h-48)*(a-min)/(max-min);
 ctx.font='12px system-ui';ctx.fillStyle='#456174';ctx.strokeStyle='#d9e1e5';
 for(let i=0;i<=4;i++){
  const a=min+(max-min)*i/4;ctx.beginPath();ctx.moveTo(48,y(a));ctx.lineTo(w-14,y(a));ctx.stroke();
  ctx.fillText(String(+a.toFixed(2)),0,y(a)+4);
 }
 ctx.fillText('00:00:00',48,h-7);ctx.textAlign='right';ctx.fillText(fmt(end),w-14,h-7);
 ctx.strokeStyle='#126671';ctx.lineWidth=1.8;ctx.beginPath();
 points.forEach(p=>ctx.lineTo(x(p[0]),y(p[m])));ctx.stroke();
 const p=points[+slider.value];ctx.fillStyle='#b24122';ctx.fillRect(x(p[0])-1,15,2,h-47);
 ctx.beginPath();ctx.arc(x(p[0]),y(p[m]),4,0,2*Math.PI);ctx.fill();
 node('reading').textContent=fmt(p[0])+' · '+p[1].toFixed(1)+' °C · '+p[2].toFixed(1)+' MiB available · '+p[3].toFixed(3)+' Mbit/s · '+p[4]+' RX drops';
}
canvas.onpointermove=e=>{
 const t=(e.offsetX-48)/(canvas.clientWidth-62)*points[points.length-1][0];
 slider.value=points.reduce((i,p,j)=>Math.abs(p[0]-t)<Math.abs(points[i][0]-t)?j:i,0);draw();
};
slider.oninput=node('which').onchange=window.onresize=draw;draw();
</script></html>"""


if __name__ == '__main__':
    os.umask(0o077)
    if len(sys.argv)!=2 or not re.fullmatch('endurance-[0-9]{8}(-[a-z])?',sys.argv[1]):
        raise SystemExit('Usage: python3 -B cluster/soak_report.py endurance-YYYYMMDD')
    folder = Path(__file__).resolve().parents[1]/'local'/sys.argv[1]
    trace = folder/'trace.jsonl'
    if not trace.exists():
        trace = folder/'trace.partial'
    marker = folder/'operator-stop.json'
    stopped = None
    if marker.exists():
        stopped = (json.loads(marker.read_bytes()), json.loads((folder/'summary.json').read_bytes()))
    (folder/'report.html').write_text(render(trace.read_bytes(), stopped), encoding='utf-8')
