#!/bin/bash
#
# run_all_tests.sh
#
# Full test workflow:
#   1. Starts a fresh Vikunja Docker test container
#   2. Creates a test user and API token
#   3. Runs ALL tests (unit + integration) against the test container
#   4. Tears down the container
#
# Usage:
#   ./run_all_tests.sh          # default: run everything
#   ./run_all_tests.sh --quick  # unit + non-integration only
#
# The test container port (18082) must not conflict with other services.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$SCRIPT_DIR"
ENV_FILE="$PROJECT_DIR/.vikunja-test.env"
QUICK=false

# Parse flags
for arg in "$@"; do
  case "$arg" in
    --quick) QUICK=true ;;
    *) echo "Unknown argument: $arg"; exit 1 ;;
  esac
done

cleanup() {
  echo ""
  echo "=== Tearing down test container ==="
  docker compose -f "$PROJECT_DIR/docker-compose.test.yml" down -v --remove-orphans 2>/dev/null || true
  # Clean up .env file
  if [[ -f "$ENV_FILE" ]]; then
    rm -f "$ENV_FILE"
    echo "Cleaned up: $ENV_FILE"
  fi
  echo "Done."
}
trap cleanup EXIT

# ── 1. Start the test environment ──────────────────────────────────
echo "=== Step 1: Starting test environment ==="
cd "$PROJECT_DIR"
source setup_vikunja_test_env.sh

# The setup script outputs the token on the last line
VIKUNJA_TEST_TOKEN=$(source "$ENV_FILE" 2>/dev/null; echo "$VIKUNJA_TEST_TOKEN")

# ── 2. Run tests ───────────────────────────────────────────────────
echo ""
echo "=== Step 2: Running tests ==="
cd "$PROJECT_DIR"

# Set the env var for the test runner
export VIKUNJA_TEST_BASE_URL="http://localhost:18082/api/v2"

if [[ "$QUICK" == true ]]; then
  # Quick mode: skip Docker entirely, run unit tests only
  echo "Quick mode: unit tests only (no Docker needed)"
  unset VIKUNJA_TEST_TOKEN VIKUNJA_TEST_BASE_URL
  python3 tests/run_tests.py
else
  # Full mode: unit + integration against test container
  echo "Full mode: all tests including integration against test container..."
  python3 tests/run_tests.py --integration
fi

TEST_EXIT=$?

# ── 3. Cleanup happens in trap ─────────────────────────────────────
exit $TEST_EXIT
