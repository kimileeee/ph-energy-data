#!/usr/bin/env bash
# One entry point for "is this code fine?". It changes no tracked files.
# It runs no scraper and no pipeline build, so it needs no outside site.
#   scripts/check.sh --fast   pipeline compiles, pipeline tests, site scripts parse
#   scripts/check.sh          the above, then the OpenAPI lint (downloads one npm package)
set -euo pipefail
cd "$(dirname "$0")/.."

uv sync --locked -q
uv run python -m compileall -q pipeline
uv run python -m pipeline.test_pipeline
for f in site/*.js; do node --check "$f"; done
[ "${1:-}" = "--fast" ] && { echo "check.sh: fast checks passed"; exit 0; }

npx --yes @redocly/cli@1.34.3 lint site/openapi.json
echo "check.sh: all checks passed"
