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
edit('m110d_rx/main.cpp',[
    ('!to_internal_rate(audio, fs, err, opt.verbose)', '(std::printf("proof whole 1 %zu\\n",audio.size()), !to_internal_rate(audio, fs, err, opt.verbose))'),
    ('while (ws.read(in, piece) > 0) {','size_t consumed=0; while (ws.read(in, piece) > 0) { consumed+=in.size();'),
    ('sr.finish();','sr.finish(); std::printf("proof stream %d %zu\\n",n,consumed);')])
edit('../m110b-appc/tools/appc_rx.cpp',[
    ('int clean = 0;', 'size_t consumed=0, count=0; int clean = 0;'),
    ('if (b.clean) ++clean;', '++count; if (b.clean) ++clean;'),
    ('decode_stream_48k([]','decode_stream_48k([&consumed]'),
    ('pcm.resize(n / 2);','consumed+=n/2; pcm.resize(n / 2);'),
    ('return std::ferror(stdin)', 'std::printf("proof stream %zu %zu\\n",count,consumed); return std::ferror(stdin)'),
    ('return 0;\n}', 'std::printf("proof whole %zu %zu\\n",count,w.samples.size()); return 0;\n}')])
