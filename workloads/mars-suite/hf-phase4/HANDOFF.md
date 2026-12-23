# Phase 4 review and execution handoff

Review branch `workload/hf-phase4` against cluster main. After review and merge, cite the actual merge commit and PR in one workload issue. Check the controller ledger first and credit any matching requests. This draft does not authorise execution.

## Request for the operator

Please run one offline primary per architecture for [modem #72](https://github.com/Alex-Pennington/mARScom-modem/issues/72#issuecomment-7993221793) under the existing general runner. Use the [paired protocol](README.md) and [native CI 51337543837](https://github.com/Alex-Pennington/mARScom-modem/actions/runs/51337543837) at modem commit `0e2ea51229ec8b82153283721a0e6d657eb8f7e3`. Validate provenance and the bundle and executable hashes in each job.yaml before staging. The verifier SHA-256 is `540e6d35f8ab15cbc6730131759acc4fb99b3fc7a1e0b7d0fc1c4227696deadc`.

| Workload directory | Manifest SHA-256 | Smoke |
|---|---|---|
| workloads/mars-suite/hf-phase4-arm64 | 750b98f59c4e4821e69bd11abfa47bbb017a9756c51a3dab49c8a1dc7a1144bb | Two boards sequentially |
| workloads/mars-suite/hf-phase4-x86 | 37aa10e4c4b412148231a33869950ba8bd2479032352490c7df9dba356a34b27 | One slot |

Run smoke first. Count 161 unique IDs per lane including smoke, 160 scored captures and 966 total outcome records per lane. Stop after one complete verified set per architecture. No soak, extra passes, RF or controller changes. Stop on smoke failure, identity mismatch or invalid receipts. Investigate privately before resuming unchanged task IDs. Preserve negative scientific results.

Reply on the execution issue with aggregate coverage, exceptions, thermal and resource stops, cross-architecture sample and outcome discrepancies, paired BER intervals, gains and regressions, exact deliveries, new false deliveries, EOM and mode errors, bursts, feedback activation, attempted and selected retries, first-block timing, CPU, peak RSS, push and finish delays and deadline misses. Keep payloads, per-seed outputs, logs, CSVs, receipts and host identities private. Apply the promotion criteria in the protocol. No automatic default change.
