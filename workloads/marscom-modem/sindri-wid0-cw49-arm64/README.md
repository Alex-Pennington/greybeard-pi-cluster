# CW49 · WID 0 split recovery with guarded header admission

January 1, 2027 · Sindri · ARM64 only. Compare the unchanged native
factor-two receiver, CW40 (veto and prefix retry), CW46 (adds split
marker recovery) and CW49 (guards eligible single-fixed header reads
including retries). See the [frozen test](https://github.com/Alex-Pennington/mARScom-modem/blob/bff88ce0fbdb87de885618e00ab4d04073f5b9c6/tests/wid0_integrity/cw49.md).
Use two independent processes per task in alternating order. Reject
unequal audio. Truth, mode and seed labels never select a receiver path.

## Preliminary Linux x86_64 evidence and ARM64 rules

- Exclude the single clean smoke. For the 92 transfer cases use bases
  26139204 through 26139504 by 100 and header seeds 26139604 and
  26139704. Compare by ID, wave, truth and outcome. Distinguish
  waveform drift from disagreement on identical samples. Keep full
  trace hashes separate because they include floating point fields.
- Independently score 92 fresh cases with all seeds offset by 800.
  Each panel has two groups of two successive bases. Per base, pair
  15 bytes with 14 bytes at seed +1 on a common draw. Test dual, dip,
  third and combined. Also require clean and other WID exact, two
  cuts without completion and two noise cases without trial IDs,
  attempts or completions per length. Score eight genuine controls
  and four one-vote cuts separately across the two header seeds.
- Preliminary exact deliveries were 21, 24, 27 and 27 of 32 stressed
  signals respectively. Of six native gains, three came from split
  recovery. No wrongs, losses or preventions. All 24 positive controls
  exact. All 20 cuts and 16 noise pairs safe. Group CPU overhead
  including scan and shadow was 13.03% on headers and 5.30% and 3.87%
  on channels. Peak process RSS was 24488 KiB. Four independent
  draws per panel limit inference. No sensitivity or promotion claim.
- Require complete unique coverage, consistent transfer, all CW46
  gains preserved and at least one extra exact split over CW40 per
  channel group in each panel. Hold on invalid evidence, any hold,
  changed signal under the guard, trial wrong, exact loss, unsafe
  control, peak decoder RSS above 65536 KiB or group trial CPU over
  1.5 times native. Report prevented IDs, attempts and wrongs
  separately. Never infer prevention from zero events.

## Reproduce a pair

Use the cluster builder environment from the repository root.

~~~sh
export OUT=$(mktemp -d)
bash workloads/marscom-modem/sindri-wid0-cw49-arm64/build.sh
cd "$OUT"
unzip sindri-wid0-cw49-arm64.zip
mkdir work result
python3 -I task.py combined-26139204 26139204 result work
python3 -I verify.py combined-26139204 26139204 result 0
~~~

The build fetches only the pinned public modem revision. It builds
the prerequisite source stages without running research panels
and checks the generated source digests. The bundle omits only the
final standalone command block from each imported Python module.
The build checks that the remaining syntax tree is unchanged. At runtime the pinned
Python scorer inspects local and global observations before the
task discards the full trace. The verifier independently derives
the truth digest, checks identity, costs, trace structure and all four
delivery classifications, and requires an exact smoke. A valid
negative result is evidence. A hold cannot pass scientific review.
Digest summaries cannot independently reconstruct every shadow
decision. The qualification negatives alter one payload digest or
one seed. No audio or decoded text is returned.

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 30.3 MiB and 1.1 s for the longest task measured, on GitHub's hosted arm64 runner: 2 of 185 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/53159567411)).
<!-- /measured -->
