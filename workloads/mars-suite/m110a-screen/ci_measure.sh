#!/usr/bin/env bash
# Run a sample of tasks from an unpacked bundle as a worker would, verify each, and print what the job file's limits
# rest on. Used by CI. Usage: ci_measure.sh BUNDLE_DIR OUT_DIR TASK...
set -uo pipefail
bundle="$(realpath "$1")"; mkdir -p "$2"; out="$(realpath "$2")"; shift 2
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2      # as the workers set them
failed=0
for id in "$@"; do
  dir="$out/$(echo "$id" | tr / _)"; mkdir -p "$dir/attempt" "$dir/work"
  seed="$(cd "$bundle" && python3 -I -c 'import json,sys; print(json.load(open("plan.json"))[sys.argv[1]]["channel_seed"])' "$id")"
  same=(--task-id "$id" --seed "$seed" --attempt-dir "$dir/attempt")
  (cd "$bundle" && taskset -c 0 python3 -I screen_task.py "${same[@]}" --work-dir "$dir/work") < /dev/null > "$dir/log" 2>&1
  code=$?; rm -rf "$dir/work"
  [ $code -ne 0 ] || { (cd "$bundle" && python3 -I verify_screen.py "${same[@]}" --exit 0) >> "$dir/log" 2>&1; code=$?; }
  if [ $code -ne 0 ]; then failed=1; echo "::error title=$id::exit $code $(tail -c 1500 "$dir/log" | tr '\n' '|')"; continue; fi
  python3 -I - "$dir/attempt/result.json" <<'P'
import json, sys
r = json.load(open(sys.argv[1])); o = r["observations"]
print("EVIDENCE", r["task_id"], r["signal"]["audio_s"], r["task_wall_s"], round(r["peak_bound_kib"] / 1024, 1),
      round(max(x["peak_kib"] for x in o) / 1024, 1), round(max(x["cpu_s"] for x in o), 2), sum(x["exact"] for x in o), len(o),
      r["host"]["machine"], sep="\t")
P
done
exit $failed
