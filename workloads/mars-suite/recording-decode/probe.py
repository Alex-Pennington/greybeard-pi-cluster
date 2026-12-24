"""TEMPORARY probe: raw receiver output for two bursts with silence between."""
import json, subprocess, sys
from pathlib import Path
B = Path(sys.argv[1]).resolve(); W = Path(sys.argv[2]).resolve(); W.mkdir(parents=True, exist_ok=True)
sys.path[:0] = [str(B/"conformance"), str(B/"pylib")]
import numpy as np, runner_lib as R, stream_rx as S
T = R.Tools(B/"build")
print("== summary tables")
for ed in ("110A","110B","110D"):
    for r in json.loads((R.TABLES/f"{ed}.json").read_text())["rows"]:
        ch = r["channel"]
        print("ROW", r["id"], r["rate_bps"], (r.get("waveform") or {}).get("wid"), r["interleaver"], r["snr_db"], r.get("max_ber"), r["kind"], ch["path_delays_ms"], ch.get("fading_bw_hz_2sigma"), ch.get("freq_offset_hz"))
def tx(kind, mode, n, seed):
    d = W/"in.bin"; d.write_bytes(np.random.Generator(np.random.PCG64(seed)).bytes(n)); o = W/"o.wav"
    if kind == "serial": c=[T.path("modem_tx_wav"),"--mode",mode,d,o]
    elif kind == "appc": c=[T.path("appc_tx"),"--mode",mode,"--out-rate",9600,"--in",d,"--out",o]
    else: c=[T.path("m110d_tx"),"--wid",mode[1:-1],"--interleaver",mode[-1].lower(),"--rate",9600,"--in",d,"-o",o]
    r = subprocess.run(list(map(str,c)),capture_output=True,text=True); print("TX",c[1:],r.returncode,r.stdout[-300:],r.stderr[-300:])
    R.convert_wav(o,W/"s.wav",9600); w=R.Wav(W/"s.wav"); print("   seconds",w.n/9600); return w.read(0,w.n)
def rx(kind, gap, *x):
    out = R.WavWriter(W/"m.wav",9600); z=np.zeros(gap*9600,"<i2"); out.write(z[:19200])
    for v in x: out.write(v); out.write(z)
    out.close()
    c=[T.path("m110d_chan"),"--snr","20","--foff","20","--ppm","50",W/"m.wav",W/"c.wav"]
    r=subprocess.run(list(map(str,c)),capture_output=True,text=True); print("CHAN",r.stdout,r.stderr)
    R.convert_wav(W/"c.wav",W/"r.wav",48000)
    w=W/kind; w.mkdir(exist_ok=True)
    if kind=="serial":
        got,st,_=S.receive_serial(T,W/"r.wav",w,{}); print("ST",st); print((w/"lan/modem.log").read_text(errors="replace"))
    elif kind=="appc":
        p=subprocess.run([str(T.path("appc_rx")),"--stream-48k","--out-dir",str(w)],input=b"".join(S.pcm_pieces(W/"r.wav")),capture_output=True); print(p.returncode,p.stdout.decode()[:12000],p.stderr.decode()[-3000:]); print(sorted(f.name for f in w.iterdir()))
    else:
        L=S._live("live_110d"); p=subprocess.run([str(T.path("m110d_rx")),"--stream","-v"],input=b"".join(S._appd_blocks(W/"r.wav",0,L)),stdout=subprocess.PIPE,stderr=subprocess.STDOUT); print(p.returncode,p.stdout.decode(errors="replace")[:12000])
for kind, mode, n in (("serial","600S",300),("serial","4800S",1200),("appc","3200S",800),("appc","12800US",3000),("appd","D3S",300)):
    for gap in (1, 6):
        print("=====",kind,mode,"gap",gap); a=tx(kind,mode,n,1); b=tx(kind,mode,n,2)
        try: rx(kind,gap,a,b)
        except Exception as e: print("EXC",type(e).__name__,e)
