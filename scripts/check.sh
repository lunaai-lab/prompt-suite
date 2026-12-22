#!/usr/bin/env bash
# Run the repository's tests and blocking guards locally. CI runs the same guards plus the
# full matrix (.github/workflows/ci.yml).
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -I .github/scripts/check_structure.py .
python3 -I .github/scripts/check_site.py docs
python3 -I .github/scripts/check_workflows.py .github/workflows
python3 -I .github/scripts/redflag_scan.py .
python3 -I .github/scripts/secret_scan.py .
python3 -I -m unittest discover -s .github/scripts -p 'test_*.py'
python3 .claude/hooks/stop_tests.py </dev/null
echo "all checks passed"
