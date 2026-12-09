#!/bin/sh

set -ex

echo Checking and formatting with ruff...
ruff format --check .

echo Python type checking...
ty check

echo Checking imports and linting with ruff...
ruff check .

echo Running tests...
start=$(date +%s)
python -m unittest discover -s tests -t .
seconds=$(( $(date +%s) - start ))
limit=${TEST_SECONDS:-8}
if [ "$seconds" -gt "$limit" ]; then
    echo "Tests took ${seconds}s, over the ${limit}s limit"
    exit 1
fi
