# Unit tests for MOSAIC automation helpers.

import sys
from pathlib import Path

# None of these tests may reach a real address. The API tests' guard sees to that.
sys.path.append(str(Path(__file__).resolve().parents[2] / "apps" / "api" / "tests"))
try:
    import network_guard
except ImportError:
    # A plain Python, which infra/terraform/README.md uses for one file, lacks the test packages.
    OFFLINE = False
else:
    network_guard.install()
    OFFLINE = True
