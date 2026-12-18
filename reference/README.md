# Phoenix Nest • Raspberry Pi pilot

Start with [the revised report](Report.md), [technical review](Review.md) and [rollout plan](Plan.md). This kit exercises scheduling, reproducible random streams, storage and recovery. Its signal is uncoded BPSK in white Gaussian noise. It contains no Phoenix modem, fading simulator, live radio interface or standards verdict.

## Local rehearsal

Use a Linux shell in this directory with Python 3.9+, Bash and GNU coreutils/findutils. Use a fresh run name every time. The smoke test starts four processes. For a small board, change -P 4 to -P 1 first.

    python3 test.py
    ./smoke.sh rehearsal
    python3 pilot.py run rehearsal 12
    python3 pilot.py check rehearsal

The duplicate leaves the original result intact. The checker requires 64 JSON records and 128 distinct seed values. Each condition uses 16 replicates of 100,000 bits. The noiseless control must have zero errors. Each noisy aggregate must be within six binomial standard deviations of 0.5 erfc(sqrt(Eb/N0)) using linear Eb/N0. This wide tolerance detects gross plumbing errors. It applies only to this independent synthetic model. The checker validates identity and aggregate counts, not authenticity. Keep the directory restricted to trusted operators.

## Audit

Run python3 audit.py directly or put one known SSH destination per line in hosts.txt, including user@host if needed. Run from this directory. The controller needs SSH keys and previously verified host keys. No agent installation, configuration writes or sudo. Audit files can contain internal addresses and kernel messages. Keep them private.

    ./fleet.sh hosts.txt before
    find before -name '*.json' | wc -l

The wrapper exits nonzero on collection failure. Review each needs_review list separately. Compare the expected inventory with actual files, hostnames and boot IDs. Missing values require manual inspection. Confirm the route selected is the wired interface. Compare clock offset, reference age, bootloader version, root policy, NIC settings and actual speed manually. Check zram backing and startup configuration even if swapon shows a single device. No swap can be acceptable after capacity testing. The audit uses the proposal's stricter zram-only preference. Diagnostics may require local permissions. A blank kernel log field differs from an empty list.

## Optional supervised load test

Use an idle, cooled board with working vcgencmd, stress-ng, a stable supply and a way to recover locally. Start at one worker, then repeat at the intended slot count with distinct output files. No audit automatically starts load.

    python3 load.py --workers 1 --seconds 30 > trial.jsonl
    python3 load.py --workers 4 > load4.jsonl

The default is 30 minutes. It checks about every ten seconds and stops on missing temperature/flag data, a nonzero throttle mask or a sample at or above 75 °C. These are conservative local limits. Sampling cannot guarantee protection between readings. Inspect frequency and logs, then repeat the audit. A CPU load test cannot measure modem memory.

## Four-node pilot

Use an existing isolated Slurm test partition with four validated nodes. Run from an identical absolute shared path visible to all workers. Require identical Python patch versions, a writable directory, working hard links within it, and Slurm output access. Verify with a small file before submitting. Set SBATCH_PARTITION if needed. Replace the example names with actual Slurm NodeNames.

    ./submit.sh pilot01 pi01 pi02 pi03 pi04
    squeue -u "$USER"
    python3 pilot.py check pilot01 --pi

The wrapper submits four interleaved arrays with one active task per host. Save all four job IDs. Each node sees all four conditions. The 128 MiB request is for this smoke test alone. Check sacct if configured, otherwise inspect Slurm logs and individual outputs. The extra --pi check requires four distinct hostnames and clean endpoint flags. Confirm model coverage and intermediate health separately.

If submission stops partway, inspect active jobs before resubmitting. Once jobs have settled, list missing IDs with

    for i in {0..63}; do test -f "pilot01/$i.json" || echo "$i"; done

For example, rerun missing ID 12 on a recovered pi01 with

    sbatch --nodelist=pi01 --array=12 pilot.sbatch pilot01

Pinned tasks wait for their assigned node. For a migration drill use a separate run with an unpinned array in a dedicated four-node partition. Its placement may use fewer than four hosts.

    python3 pilot.py init recovery
    sbatch pilot.sbatch recovery
    python3 pilot.py check recovery

Each job flushes a private temporary file and publishes it by hard link without overwriting a winner. On unsupported filesystems stop and use a compatible share. After an interrupted write, hidden or temporary non-JSON files may remain. Archive the run after all jobs exit. Inspect conflicts and scheduler failures even if the checker passes. A successful check cannot prove the server has durable backups. A code or Python change requires a new run.
