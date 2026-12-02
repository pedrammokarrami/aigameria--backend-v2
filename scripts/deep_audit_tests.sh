#!/usr/bin/env bash
# Run the strict 6-criteria audit against the container, and optionally the
# public Nginx route; then run the codebase-only $0/keyless audit.
#
#   bash scripts/deep_audit_tests.sh http://127.0.0.1:8095
#   bash scripts/deep_audit_tests.sh http://127.0.0.1:8095 https://<domain>/aigameria-ai
set -uo pipefail

BASE="${1:-http://127.0.0.1:8095}"
PUBLIC_BASE="${2:-}"
TIMEOUT="${AIGAMERIA_AUDIT_TIMEOUT:-180}"
status=0

echo "### codebase audit ($0 / keyless) ###"
python3 "$(dirname "$0")/deep_audit_tests.py" --audit-only || status=1

echo
echo "### live audit: ${BASE} ###"
python3 "$(dirname "$0")/deep_audit_tests.py" --base "$BASE" --timeout "$TIMEOUT" || status=1

if [ -n "$PUBLIC_BASE" ]; then
  echo
  echo "### live audit via Nginx: ${PUBLIC_BASE} ###"
  python3 "$(dirname "$0")/deep_audit_tests.py" --base "$PUBLIC_BASE" --timeout "$TIMEOUT" || status=1
fi

exit "$status"
