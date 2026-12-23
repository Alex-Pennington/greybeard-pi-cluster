#!/usr/bin/env bash
# Run one row's timing tasks from an unpacked bundle under the limits of the job file, and verify each. Used by CI.
# Usage: ci_measure.sh ARCH ROW BUNDLE_DIR OUT_DIR
# Prints one evidence.tsv line per task. Before evidence.tsv exists the limits are far above need.
set -uo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
arch="$1"; bundle="$(realpath "$3")"; mkdir -p "$4"; out="$(realpath "$4")"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2      # as the workers set them
failed=0
while read -r id row channel seconds seed peak guard; do
  dir="$out/$row-$channel-$seconds"; mkdir -p "$dir/attempt" "$dir/work"
  same=(--task-id "$id" --row "$row" --channel "$channel" --seconds "$seconds" --seed "$seed" --guard-mib "$guard" --attempt-dir "$dir/attempt")
  (cd "$bundle" && ulimit -v $(((peak + 256) * 1024)) &&
     taskset -c 0 python3 -I timing_task.py "${same[@]}" --work-dir "$dir/work") > "$dir/log" 2>&1
  code=$?; rm -rf "$dir/work"
  [ $code -ne 0 ] || { (cd "$bundle" && python3 -I verify_timing.py "${same[@]}" --exit 0) >> "$dir/log" 2>&1; code=$?; }
  if [ $code -ne 0 ]; then failed=1; echo "::error title=$id::exit $code $(tail -c 1500 "$dir/log" | tr '\n' '|')"; continue; fi
  tail -1 "$dir/log"
  python3 -I - "$arch" "$dir/attempt/timing.json" <<'P'
import json, sys
t = json.load(open(sys.argv[2])); run = t["receiver_runs"][-1]
print("EVIDENCE", sys.argv[1], *(t[k] for k in ("row", "channel", "seconds", "signal_s", "cpu_s", "wall_s", "task_wall_s", "peak_mib")),
      run["vmpeak_mib"], t["runner_peak_mib"], t["bit_errors"], t["bits"], t["load_before"], t["host"]["model"] or "unnamed arm64", sep="\t")
P
done < <(python3 -I "$here/gen_job.py" list "$arch" "$2")
exit $failed
