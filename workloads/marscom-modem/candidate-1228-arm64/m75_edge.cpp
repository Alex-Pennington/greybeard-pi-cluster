// m75_edge - one 75 bps recording through ModemRX (AUTO), whole or streaming, in one process.
//
// usage: m75_edge whole|stream AUDIO.s16   (48 kHz mono, raw signed 16-bit little-endian)
//
// Prints one last line: EDGE success eom excised_frames peak_rss_kib payload_hex (or - for no bytes).
// The streaming receiver is fed 4800 samples at a time. The peak is VmHWM of this process.
#include "api/modem.h"
#include "m110a/m75_rx.h"

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

using namespace m110a;
using namespace m110a::api;

int main(int argc, char** argv) {
    if (argc != 3) return 2;
    const std::string how = argv[1];
    if (how != "whole" && how != "stream") return 2;
    std::ifstream in(argv[2], std::ios::binary);
    if (!in) return 2;
    in.seekg(0, std::ios::end);
    const size_t n = size_t(in.tellg()) / 2;
    in.seekg(0);
    Samples x(n);
    std::vector<int16_t> raw(65536);
    for (size_t at = 0; at < n;) {
        const size_t take = std::min(raw.size(), n - at);
        if (!in.read(reinterpret_cast<char*>(raw.data()), long(take * 2))) return 2;
        for (size_t i = 0; i < take; i++) x[at + i] = raw[i] / 32768.0f;
        at += take;
    }
    RxConfig cfg;
    cfg.sample_rate = 48000;
    cfg.mode = Mode::AUTO;
    m75::last_rx() = m75::RxOut();
    ModemRX rx(cfg);
    DecodeResult r;
    if (how == "whole") {
        r = rx.decode(x);
    } else {
        rx.start();
        for (size_t i = 0; i < x.size(); i += 4800)
            rx.push_samples(Samples(x.begin() + long(i), x.begin() + long(std::min(x.size(), i + 4800))));
        r = rx.finish();
    }
    long peak = -1;
    std::ifstream status("/proc/self/status");
    for (std::string line; std::getline(status, line);)
        if (line.compare(0, 6, "VmHWM:") == 0) peak = std::stol(line.substr(6));
    std::cout.flush();
    std::printf("\nEDGE %d %d %ld %ld ", int(r.success), int(r.eom_sequence), long(m75::last_rx().excised_frames), peak);
    for (uint8_t c : r.data) std::printf("%02x", unsigned(c));
    std::printf("%s\n", r.data.empty() ? "-" : "");
    return 0;
}
