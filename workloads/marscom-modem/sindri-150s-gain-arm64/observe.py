"""Build-only worker limits and completion counters, pinned source only."""
from pathlib import Path


def edit(name, changes):
    p=Path(name)
    s=p.read_text()
    for before,after in changes:
        if s.count(before)!=1:
            raise ValueError((p,before))
        s=s.replace(before,after)
    p.write_text(s)


edit('src/m110a/m75_parallel.h', [('std::min<long>({8, std::thread::hardware_concurrency(), last - first})','1')])
edit('src/m110d/appd_rx.h', [('count < 1000000 ? 1 : std::clamp(std::thread::hardware_concurrency(), 1u, 8u)','1')])
edit('api/modem_rx.cpp', [('void stream_fallback() {','void stream_fallback() { std::printf("fallback=1\\n");')])
edit('test/rx/stream_vs_whole.cpp', [
    ('const bool same = w.data', 'printf("cat_hash=%s seq_w=%d seq_s=%d frames=%zu\\n", hash(cat).c_str(), int(w.eom_sequence), int(s.eom_sequence), x.size()); const bool same = w.data')])

feed = '            S.fec_input.insert(S.fec_input.end(), v.begin(), v.end());'
gate = '        r.below_quality = !r.passes;'
edit('api/modem_rx.cpp', [
    (feed, r'''            std::fprintf(stderr,"SOFT");
            for (auto x:v) std::fprintf(stderr," %d",int(x));
            std::fprintf(stderr,"\n");
''' + feed),
    (gate, r'''        std::fprintf(stderr,"GATE %zu %d %.9g %.9g %.9g %.9g %ld\n",b,int(scored),
            double(q_span),double(r.quality_threshold_db),double(q),
            double(r.block_quality_threshold_db),long(S.eom_bit));
''' + gate)])
anchor = '            if (S.dfe) S.dfe->advance(S.pcv(), S.eof, S.eq);'
trial = r'''
            if (S.dfe && S.mcfg.bps==150 && S.bf==36) {
                auto trial = S.pcv();
                for (auto& v:trial) v *= 2.f;
                S.dfe->advance(trial,S.eof,S.eq);
            } else
'''
src = Path('api/modem_rx.cpp').read_text()
if src.count(anchor)!=1: raise ValueError('DFE site')
Path('api/trial.cpp').write_text(src.replace(anchor,trial+anchor))
