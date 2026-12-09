#!/bin/sh
set -eu

# Run the unit tests first, then the DNS-specific tests, and finally
# the end-to-end integration test with multiple MiniMail servers.
python -m unittest discover -s tests -p 'test_*.py' -v
python tests/test_nameserver.py
python tests/live_integration.py
