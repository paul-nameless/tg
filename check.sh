#!/bin/sh

set -ex

echo Checking and formatting with ruff...
ruff format --check .

echo Python type checking...
ty check

echo Checking imports and linting with ruff...
ruff check .

echo Running tests...
start=$(python -c "import time; print(time.time())")
python -m unittest discover -s tests -t .
python -c "import sys, time; took = time.time() - $start; limit = float('${TEST_SECONDS:-8}'); print(f'Tests took {took:.1f}s, limit {limit:g}s'); sys.exit(took > limit)"
