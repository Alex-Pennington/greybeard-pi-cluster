# HF equalisation Phase 2 | Paired protocol

[ARM64](../hf-phase2-arm64/) · [x86-64](../hf-phase2-x86/) · [Application and reference](https://github.com/Alex-Pennington/mARScom-modem/tree/8adef19deff11b134a6d6ab35a067cbd4f0b4146/experiments/hf-phase2) · [CI build](https://github.com/Alex-Pennington/mARScom-modem/actions/runs/51179789191)

The original HF primer exercise (#21, #25) tested fixed taps. This study uses fresh independent trials to quantify the effects of time variation, delayed energy and incorrect feedback. Matching manifests allow an architecture comparison. Each lane has its own primary and soak. Use the general runner and the existing health and recovery policies.

## Experimental design

| Variable | Levels |
|---|---|
| Excess delay | 0.5, 1, 2, 5 ms at 2 ksymbol/s (1, 2, 4, 10 symbols) |
| Gaussian Doppler width 2σ | 0.5, 1, 1.5, 5 Hz |
| Es/N0 | 4, 10, 16, 20 dB |
| Replicates | 8 independent seeds per cell, reused across receivers, lanes and repeats |
| Denominator | 65,536 bits per trial, 524,288 per cell, 33,554,432 unique bits per receiver |

This extends §§2 and 4 of the HF Channel Equalisation Primer. Two independent equal-power complex Rayleigh paths use 64 Gaussian-weighted tones each with Gaussian frequencies centered at zero. Gains at 10 ms intervals are linearly interpolated. This finite approximation to a single-component Watterson channel omits mode splitting. The delay is path separation, not RMS spread. Perfect channel snapshots are held for 20 symbols. The five-observation ZF and MMSE filters see up to two delay intervals ahead. The causal DFE uses true guards only for startup. Its diagnostic twin uses true delayed symbols throughout. These assumptions matter when interpreting comparisons. The application README specifies the exact generator, variance and alignment.

## Review and decision

Validate each job from the cluster root with `python3 -B provision/general_job.py check workloads/mars-suite/hf-phase2-arm64/job.yaml` and the corresponding x86 path. Both bundles use the same Python source and digest. Native CI runs a known answer before packaging. The reference shares the waveform generator, independently evaluates the receivers with dense least squares and separate feedback chains, and supplies fixed digests. The application's test.py covers filter limits, fading power and autocorrelation, seed identity and corrupt output. This checks repeatability and implementation agreement without independently validating the entire propagation model.

Keep only winning receipts for analysis, and retain failed evidence separately. Organise each complete set privately as ROOT/TASK_ID/result.json. Run `python3 -B summary.py ARM_PRIMARY X86_PRIMARY` in the application directory, adding complete soak roots for exact comparisons. It rejects missing or altered results and gives a 64-row CSV. Report error counts and BER for each receiver, feedback-induced errors, errors rescued by feedback, maximum consecutive DFE errors, and paired BER differences against MMSE. The identity dfe − genie = propagated − rescued must hold. Report descriptive 95% t intervals over seed-level differences, with no multiple-comparison claim. Treat repeated seeds as paired observations. Never pool architectures or repeat passes to increase the denominator.

Report full-task median and p95 runtime, total wall time, peak RSS, thermal peaks where available, refusals, retries and losses separately by architecture and pass. Keep dispatch wait separate from worker runtime. These are end-to-end task costs, not isolated filter timings. No receiver is required to win.

## Soak nomination

Request one primary per manifest. Then nominate five completed idle passes per architecture at priority 100, behind lower numbers on the first turn and round robin thereafter. Each entry follows its own completed primary and unchanged registered manifest. Yield to primary work. Use a fresh request and fresh computations each pass. Expect 2,560 byte comparisons per lane and 5,120 total. Stop each entry at five completed passes. Investigate any mismatch, even if a retry succeeds. Preserve the baseline, pause affected repeats, check source, runtime, numeric decisions and board health, then require operator review before resuming. A failed pass halts its entry. Report aggregate outcomes on the workload issue. Raw records stay on the controller.
