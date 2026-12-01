#!/usr/bin/env bash
# Usage: agents_map_tools.sh <sync-plan|audit-metrics|ci-check> [options] [repo_root]
set -u
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
exec python3 "$SCRIPT_DIR/agents_map_tools.py" "$@"