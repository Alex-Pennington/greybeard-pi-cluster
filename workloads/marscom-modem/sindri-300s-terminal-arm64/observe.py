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

point = '            S.fec_input.insert(S.fec_input.end(), v.begin(), v.end());'
trace = r"""
            if (S.blocks_fed<12) {
                MultiModeInterleaver obs(S.codec->config().interleaver);
                if (soft.size()!=720 || v.size()!=360) std::abort();
                std::vector<soft_bit_t> lo(720),hi(720);
                for (size_t i=0;i<720;i++) { lo[i]=i%100; hi[i]=i/100; }
                lo=obs.deinterleave(lo);
                hi=obs.deinterleave(hi);
                const auto d=obs.deinterleave(soft);
                std::fprintf(stderr,"T663 map");
                for (size_t i=0;i<720;i++) {
                    int pos=100*hi[i]+lo[i];
                    if (pos<0 || pos>=720 || d[i]!=soft[pos]) std::abort();
                    std::fprintf(stderr," %d %d",pos,int(d[i]));
                }
                for (size_t i=0;i<360;i++) {
                    int j=4*(i/2)+i%2;
                    if (v[i]!=std::clamp(int(d[j])+d[j+2],-127,127)) std::abort();
                }
                std::fprintf(stderr,"\n");
            }
"""
edit("api/modem_rx.cpp", [(point,trace+point)])

point = '        r.below_quality = !r.passes;\n        r.last = last;'
trace = r"""
        {
            // Only the decided bits available at creation. No Viterbi flush or future data.
            const size_t width = static_cast<size_t>(S.ib);
            const size_t n = std::min(S.bits.size(), S.fec_input.size()/2);
            auto counts = M110ACodec::fec_block_mismatches(S.fec_input,S.bits,2*width);
            const long disagreements = n >= (b+1)*width ? long(counts.at(b)) : -1L;
            long nonzero = 0;
            for (size_t i=2*b*width; i<std::min(2*(b+1)*width,2*n); ++i)
                nonzero += S.fec_input[i]!=0;
            std::fprintf(stderr,"T663 %zu %zu %zu %d %d %d %d %zu %zu %ld %ld %.9g %.9g %.9g %.9g\n",
                b,from,to,int(S.eof),int(S.mmse),int(scored),int(r.passes),width,n,
                disagreements,nonzero,double(q_span),double(r.quality_threshold_db),
                double(q),double(r.block_quality_threshold_db));
        }

        if (b==10) {
            if ((S.bits.size()!=1946 && S.bits.size()!=2126) || S.fec_input.size()!=2*(S.bits.size()+34)) std::abort();
            std::fprintf(stderr,"T663 final %ld",long(S.eom_bit));
            for (auto x:S.bits) std::fprintf(stderr," %d",int(x));
            std::fprintf(stderr,"\n");
        }
"""
edit("api/modem_rx.cpp", [(point,trace+point)])
