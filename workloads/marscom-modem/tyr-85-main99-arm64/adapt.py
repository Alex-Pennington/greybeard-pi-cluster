"""Replace only the fixture's reporter and expose the following mode and trial count."""
from pathlib import Path
s = Path('paired.cpp').read_text()
s = s[:s.index('#ifdef CURRENT_RX')] + r'''
    const auto* p = reinterpret_cast<const unsigned char*>(audio.data());
    uint64_t hash = 14695981039346656037ULL;
    for (size_t i=0;i<audio.size()*sizeof(float);++i)
        hash = (hash ^ p[i]) * 1099511628211ULL;
#ifdef CANDIDATE
    for (int arm=-1; arm<=1; ++arm) {
        RxConfig cfg;
        if (arm==0) cfg.busy_recovery=RxConfig::BusyRecovery::direct;
        if (arm==1) cfg.busy_recovery=RxConfig::BusyRecovery::probes;
#else
    for (int arm=-2; arm==-2; ++arm) {
        RxConfig cfg;
#endif
        const auto start = std::clock();
        const auto bursts = decode_audio(audio,kTxRate,cfg);
        const auto elapsed = std::clock()-start;
        std::printf("%s %llu %d %d %zu %zu %016llx %zu %lld\n", test,
          (unsigned long long)channel.seed, int(channel.snr_db), arm, join,
          audio.size(), (unsigned long long)hash, bursts.size(), (long long)elapsed);
        for (const auto& b : bursts) {
            std::printf("%ld %s %d %d %zu %d %zu ", long(b.start_sample),
              mode_name(b.mode).c_str(), int(b.eom_seen), int(b.clean),
              b.bits.size(), b.frames, b.blocks.size());
            for (auto v:b.bytes) std::printf("%02x",unsigned(v));
            std::puts("");
        }
    }
''' + s[s.index('}\n}  // namespace'):]
s = s.replace('argc != 4','argc != 6').replace('trial < 12','trial < std::stoi(argv[5])')
s = s.replace('next_tx.lead_silence_s = 0;', '''
    if (std::string(argv[4])!="-") {
        int n=std::stoi(argv[4]);
        next_tx.mode = {Rate(n/6+1),Intlv(n%6+1)};
        if (!mode_valid(next_tx.mode)) return 2;
    }
    next_tx.lead_silence_s = 0;''')
Path('panel.cpp').write_text(s)
