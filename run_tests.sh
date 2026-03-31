#!/bin/bash
# run_tests.sh - Run pytest test suite
#
# Runs all tests in tests/ directory with coverage reporting.
# Creates an in-memory SQLite database for testing (no state persists).
#
# Usage: ./run_tests.sh
#
set -e

echo "🧪 Running IIIS OnCall Agent test suite..."

# Run pytest with coverage
pytest tests/ -v --cov=. --cov-report=term-missing --cov-report=html

echo ""
echo "✅ All tests passed!"
echo "📈 Coverage report: htmlcov/index.html"
