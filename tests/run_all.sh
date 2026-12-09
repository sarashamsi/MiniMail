#!/bin/sh
set -eu

# Run all unittest-based tests currently present in tests/.
# This automatically includes test_store_edge_cases.py after it is merged.
python -m unittest discover -s tests -p 'test_*.py' -v

# The DNS integration test is a standalone script, not a unittest.TestCase.
python tests/test_nameserver.py
