# Unit tests for MOSAIC automation helpers.

import sys
from pathlib import Path

# None of these tests may reach a real address. The API tests' guard sees to that. It works in a
# plain Python too, which infra/terraform/README.md uses for one file.
sys.path.append(str(Path(__file__).resolve().parents[2] / "apps" / "api" / "tests"))
import network_guard

network_guard.install()
