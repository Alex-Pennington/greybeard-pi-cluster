#!/usr/bin/env bash
# Run a sample of tasks from an unpacked bundle as a worker would, verify each, and print what the job files' limits
# rest on. Used by CI. Usage: ci_measure.sh ARCH VMEM_MIB BUNDLE_DIR OUT_DIR TASK...
# VMEM_MIB caps the address space of every process, as an x86 slot does (peak_ram_mib + 256); 0 for none.
set -uo pipefail
arch="$1"; vmem="$2"; bundle="$(realpath "$3")"; mkdir -p "$4"; out="$(realpath "$4")"; shift 4
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2      # as the workers set them
failed=0
for id in "$@"; do
  dir="$out/$(echo "$id" | tr / _)"; mkdir -p "$dir/attempt" "$dir/work"
  seed="$(cd "$bundle" && python3 -I -c 'import json,sys; print(json.load(open("plan.json"))[sys.argv[1]]["channel_seed"])' "$id")"
  same=(--task-id "$id" --seed "$seed" --attempt-dir "$dir/attempt")
  (cd "$bundle" && { [ "$vmem" = 0 ] || ulimit -v $((vmem * 1024)); } &&
     taskset -c 0 python3 -I screen_task.py "${same[@]}" --work-dir "$dir/work") < /dev/null > "$dir/log" 2>&1
  code=$?; rm -rf "$dir/work"
  [ $code -ne 0 ] || { (cd "$bundle" && python3 -I verify_screen.py "${same[@]}" --exit 0) >> "$dir/log" 2>&1; code=$?; }
  if [ $code -ne 0 ]; then failed=1; echo "::error title=$id::exit $code $(tail -c 1500 "$dir/log" | tr '\n' '|')"; continue; fi
  python3 -I - "$arch" "$dir/attempt/result.json" <<'P'
import json, sys
r = json.load(open(sys.argv[2])); o = r["observations"]
print("EVIDENCE", sys.argv[1], r["task_id"], r["signal"]["audio_s"], r["task_wall_s"], round(r["peak_bound_kib"] / 1024, 1),
      round(max(x["peak_kib"] for x in o) / 1024, 1), round(max(x["cpu_s"] for x in o), 2), sum(x["exact"] for x in o), len(o), sep="\t")
P
done
exit $failed
