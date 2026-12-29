#!/bin/sh
# Run from any directory after installing the project's pinned Playwright and Chromium.
set -eu
cd "$(dirname "$0")/.."
playwright=${1:-pilot/node_modules/playwright}
python3 benchmarks/dashboard.py --check
python3 benchmarks/projects.py --check
python3 benchmarks/controls.py --check
python3 benchmarks/availability.py --check
python3 benchmarks/netlify.py --check
python3 benchmarks/outbox.py --check
python3 benchmarks/round.py
node benchmarks/flat.cjs "$playwright" --check
python3 -m console.threat_benchmark
