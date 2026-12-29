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


edit('../m110b-appc/tools/appc_rx.cpp',[
    ('int clean = 0;', 'size_t consumed=0, count=0; int clean = 0;'),
    ('if (b.clean) ++clean;', '++count; if (b.clean) ++clean;'),
    ('decode_stream_48k([]','decode_stream_48k([&consumed]'),
    ('pcm.resize(n / 2);','consumed+=n/2; pcm.resize(n / 2);'),
    ('return std::ferror(stdin)', 'std::printf("proof stream %zu %zu\\n",count,consumed); return std::ferror(stdin)'),
    ('return 0;\n}', 'std::printf("proof whole %zu %zu\\n",count,w.samples.size()); return 0;\n}')])

src = Path('../m110b-appc/src')
anchor = '    out.bits.resize(llr.size());'
text = (src/'appc_rx.cpp').read_text()
assert text.count(anchor)==1
trace = r'''
    if (f0 == 0 || f0 == 1) {
      std::fprintf(stderr,"S768 %d %d",variant,int(f0));
      for (auto v : llr) std::fprintf(stderr," %.9g",double(v));
      std::fprintf(stderr,"\n");
    }
'''
(src/'observer.cpp').write_text(text.replace(anchor,trace+anchor))
