#!/usr/bin/env bash
# Run the sync tests (and the GUI folder tests that drive the syncer) N times in a row (default 20) and report flakiness.
#   scripts/flaky_check.sh [runs] [pytest args...]
# Exit code 0 only when every run passed.
set -u
runs="${1:-20}"
shift || true
passed=0
failed=0
start=$(date +%s)
for i in $(seq 1 "$runs"); do
  if out=$(uv run pytest tests/test_sync.py tests/test_gui_hooks.py tests/test_gui_folders.py -q --no-cov -p no:cacheprovider "$@" 2>&1); then
    passed=$((passed + 1))
    echo "run $i/$runs: ok ($(echo "$out" | tail -1))"
  else
    failed=$((failed + 1))
    echo "run $i/$runs: FAILED"
    echo "$out" | grep -E "^(FAILED|ERROR)" | sed 's/^/    /'
  fi
done
echo "sync tests: $passed/$runs runs passed, $failed failed, $(( $(date +%s) - start )) s"
[ "$failed" -eq 0 ]
