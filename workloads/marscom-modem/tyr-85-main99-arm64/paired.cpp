// Synthetic paired following-burst replay for issue 85.
#ifndef CURRENT_RX
#include "appc_research.h"
#endif
#include "appc_rx.h"
#include "appc_tx.h"
#include "channel.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <limits>
#include <random>

#include "channel/appe_channel.h"
#include <string>
#include <vector>

namespace {
using namespace appc;

void insert_marker(std::vector<uint8_t>& payload, size_t offset) {
  for (int j = 0; j < 32; ++j) {
    const size_t byte = offset + j / 8;
    if (j % 8 == 0) payload[byte] = 0;
    payload[byte] |= ((kEom >> (31 - j)) & 1u) << (j % 8);
  }
}

std::vector<float> make_audio(const TxConfig& tx, const std::vector<uint8_t>& payload,
                              const ChannelConfig& channel) {
  const auto bb = tx_baseband(tx, payload);
  return apply_channel(bb, kTxRate, channel, tx.level, tx.lead_silence_s * kTxRate,
                       bb.size() - tx.tail_silence_s * kTxRate);
}

void score(const char* test, const ChannelConfig& channel, const std::vector<float>& audio, const std::vector<uint8_t>& first,
           const std::vector<uint8_t>& second, size_t join) {
#ifdef CURRENT_RX
  const int start = -1;  // also record unmodified stock policy
#else
  const int start = 0;
#endif
  for (int arm = start; arm <= 1; ++arm) {
    RxConfig cfg;
#ifdef CURRENT_RX
    using Policy = RxConfig::BusyRecovery;
    cfg.busy_recovery = arm < 0 ? Policy::off : arm ? Policy::probes : Policy::direct;
#else
    research::terminal_fill_eom = research::disjoint_eom_lookahead = true;
    research::overlap_eom_fill = research::overlap_eom_lookahead = true;
    research::busy_sync_override = true;
    research::busy_sync_threshold = 0.82;
    research::busy_probe_assist = arm == 1;
#endif
    const auto cpu_start = std::clock();
    const auto bursts = decode_audio(audio, kTxRate, cfg);
    const double cpu_ms = 1000.0 * (std::clock() - cpu_start) / CLOCKS_PER_SEC;
    const Burst* initial = nullptr;
    const Burst* following = nullptr;
    for (const auto& burst : bursts) {
      if (burst.start_sample < long(join) - 480) {
        if (!initial) initial = &burst;
      } else if (!following) {
        following = &burst;
      }
    }
    const bool first_exact = initial && initial->eom_seen && initial->bits.size() == first.size() * 8 && initial->bytes == first;
    const bool second_exact = following && !second.empty() && following->eom_seen && following->bits.size() == second.size() * 8 && following->bytes == second;
    const bool aligned = initial && initial->bits.size() % 8 == 0;
    double max_soft = -1;
    double min_snr = std::numeric_limits<double>::infinity();
    if (initial) {
      for (const auto& block : initial->blocks) {
        max_soft = std::max(max_soft, block.soft_ber);
        min_snr = std::min(min_snr, block.snr_db);
      }
    }
    const bool first_clean = initial && initial->clean;
    const bool second_clean = following && following->clean;
    const bool wrong = (first_clean && !first_exact) || (second_clean && !second_exact);
    int extra_clean = 0;
    for (const auto& b : bursts)
      if (&b != initial && &b != following && b.clean) ++extra_clean;
    std::printf("{\"test\":\"%s\",\"seed\":%llu,\"snr\":%d,\"arm\":%d,\"burst_count\":%zu,\"extra_clean\":%d,"
                "\"first_exact\":%d,\"second_exact\":%d,\"first_clean\":%d,\"second_clean\":%d,"
                "\"wrong\":%d,\"first_bits\":%zu,\"first_blocks\":%zu,\"first_end_s\":%.9f,"
                "\"second_start\":%ld,\"first_aligned\":%d,\"max_soft\":%.9g,\"min_block_snr\":%.9g,\"first_frames\":%d,\"second_pass_selected\":%d,\"second_join_error\":%ld,\"decode_cpu_ms\":%.3f}\n",
                test, (unsigned long long)channel.seed, int(channel.snr_db), arm, bursts.size(), extra_clean,
                first_exact, second_exact, first_clean, second_clean, wrong,
                initial ? initial->bits.size() : 0, initial ? initial->blocks.size() : 0,
                initial ? initial->end_s : -1, following ? following->start_sample : -1, aligned, max_soft,
                min_snr == std::numeric_limits<double>::infinity() ? -999 : min_snr,
                initial ? initial->frames : 0, initial && initial->second_pass, following ? following->start_sample - long(join) : -1, cpu_ms);
  }
}
}  // namespace

int main(int argc, char** argv) {
    using namespace appc;
    if (argc != 4) return 2;
    std::string family(argv[3]);
    const bool probe_decoy = family == "decoy";
    const bool continuous_6400 = family == "6400";
    if (!probe_decoy && !continuous_6400 && family != "3200") return 2;
    TxConfig tx;
    tx.mode = {Rate::R6400, Intlv::S};
    ChannelConfig channel;
    channel_preset("poor", channel);
    channel.snr_db = std::stoi(argv[1]);
    const int seed = std::stoi(argv[2]);
    appe::Config config;
    config.bp_lo_hz = 300;
    config.bp_hi_hz = 2700;
    const auto filter = appe::audio_filter(config, int(kTxRate));
    const size_t block = info_bits_per_block(tx.mode) / 8;
    std::vector<uint8_t> following;
    std::vector<float> next;
    TxConfig next_tx;
    ChannelConfig next_channel;
    const bool continuous = !probe_decoy;
    std::vector<cf> next_bb;
    tx.tail_silence_s = 0;
    next_tx.mode = {continuous_6400 ? Rate::R6400 : Rate::R3200, Intlv::S};
    next_tx.lead_silence_s = 0;
    next_channel.snr_db = 6;
    following.assign(64, 0xa5);
    if (continuous) next_bb = tx_baseband(next_tx, following);
    for (int trial = 0; trial < 12; ++trial) {
      channel.seed = seed + trial;
      if (probe_decoy) {
        next_channel.seed = channel.seed + 100000;
        next = make_audio(next_tx, following, next_channel);
        const int kept_frames = probe_decoy ? 8 : 0;
        const size_t signal_end = (kSyncLen + kModeBlockLen + kept_frames * kFrameLen) * 4 + 32;
         {
          ChannelConfig noiseless = next_channel;
          noiseless.snr_db = std::numeric_limits<double>::infinity();
          const auto signal = make_audio(next_tx, following, noiseless);
          for (size_t i = signal_end; i < next.size(); ++i) next[i] -= signal[i];
        }
        std::vector<double> filtered(next.begin(), next.end());
        appe::run_biquads(filter, filtered);
        next.assign(filtered.begin(), filtered.end());
      }
      std::mt19937 rng(0x561290adu ^ uint32_t(channel.seed));
      const size_t suffix = 4 + rng() % (block / 4);
      const size_t length = block + 20 + suffix;
      std::vector<uint8_t> ordinary(length);
      for (auto& byte : ordinary) byte = uint8_t(rng());
      for (const std::string label : {"ordinary", "earlier_block"}) {
        auto payload = ordinary;
        if (label == "earlier_block") insert_marker(payload, 8 + rng() % (block / 4));
        std::vector<float> audio;
        size_t join;
        if (continuous) {
          auto bb = tx_baseband(tx, payload);
          join = bb.size();
          bb.insert(bb.end(), next_bb.begin(), next_bb.end());
          audio = apply_channel(bb, kTxRate, channel, tx.level, tx.lead_silence_s * kTxRate,
                                bb.size() - next_tx.tail_silence_s * kTxRate);
        } else {
          audio = make_audio(tx, payload, channel);
          join = audio.size();
        }
        std::vector<double> filtered(audio.begin(), audio.end());
        appe::run_biquads(filter, filtered);
        audio.assign(filtered.begin(), filtered.end());
        audio.insert(audio.end(), next.begin(), next.end());
        std::string fixture = label;
        if (continuous) fixture = (continuous_6400 ? "continuous_6400_" : "continuous_") + label;
        else fixture = "probe_decoy_" + label;
        score(fixture.c_str(), channel, audio, payload,
              probe_decoy ? std::vector<uint8_t>{} : following, join);
      }
    }
}
