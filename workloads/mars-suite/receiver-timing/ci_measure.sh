#!/usr/bin/env bash
# Run timing tasks from an unpacked bundle, one after another, each in its own directory. Used by CI.
# Usage: ci_measure.sh BUNDLE_DIR OUT_DIR GUARD_MIB ROW:CHANNEL:SECONDS:SEED ...
set -uo pipefail
bundle="$(realpath "$1")"; mkdir -p "$2"; out="$(realpath "$2")"; guard="$3"; shift 3
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2      # as the workers set them
failed=0
for spec in "$@"; do
  IFS=: read -r row channel seconds seed <<< "$spec"
  id="timing/$row/$channel/${seconds}s/s$seed"; dir="$out/$row-$channel-$seconds-$seed"
  mkdir -p "$dir/attempt" "$dir/work"
  (cd "$bundle" && taskset -c 0 python3 -I timing_task.py --task-id "$id" --row "$row" --channel "$channel" --seconds "$seconds" \
     --seed "$seed" --guard-mib "$guard" --attempt-dir "$dir/attempt" --work-dir "$dir/work") > "$dir/log" 2>&1
  code=$?; rm -rf "$dir/work"
  if [ $code -eq 0 ]; then
    (cd "$bundle" && python3 -I verify_timing.py --task-id "$id" --row "$row" --channel "$channel" --seconds "$seconds" \
       --seed "$seed" --guard-mib "$guard" --attempt-dir "$dir/attempt" --exit 0) >> "$dir/log" 2>&1; code=$?
  fi
  if [ $code -ne 0 ]; then failed=1; echo "::error title=$id::exit $code $(tail -c 1500 "$dir/log" | tr '\n' '|')"; else tail -1 "$dir/log"; fi
done
exit $failed
