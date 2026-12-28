"""The script tests share the API tests' guard, so none of them can reach a real address."""

import subprocess
import sys
import unittest
import urllib.request
from pathlib import Path

import scripts.tests  # noqa: F401 - keeps these tests on this computer

HERE = Path(__file__).resolve().parent
IMPORT = "import scripts.tests"

# The import of the guard comes first. If it fails, nothing is tried.
PLAIN = """
import importlib.util, socket, subprocess
import scripts.tests, network_guard

assert importlib.util.find_spec("httpx") is None, "This isn't a plain Python"
for attempt in (
    lambda: socket.gethostbyname("guard.invalid"),
    lambda: socket.create_connection(("192.0.2.1", 443), timeout=2),
    lambda: subprocess.run(["Z:/nowhere/az.cmd", "not-a-command"]),
):
    try:
        attempt()
    except network_guard.NetworkRefused as refusal:
        print(refusal)
"""


class NetworkGuardTests(unittest.TestCase):
    def test_a_call_to_another_computer_is_refused(self) -> None:
        # Reserved, so that nothing answers there even if the guard is broken.
        with self.assertRaisesRegex(BaseException, r"tried to reach guard\.invalid\."):
            urllib.request.urlopen("https://guard.invalid/", timeout=2)

    def test_every_file_brings_the_guard_with_it(self) -> None:
        """``unittest discover`` without ``-t .`` doesn't import this folder's ``__init__.py``."""

        for file in sorted(HERE.glob("test_*.py")):
            with self.subTest(file.name):
                lines = file.read_text(encoding="utf-8").splitlines()
                self.assertTrue(any(line.startswith(IMPORT) for line in lines), f"Add: {IMPORT}")

    def test_a_plain_python_has_the_guard_too(self) -> None:
        """infra/terraform/README.md runs one of these files without any package installed."""

        ran = subprocess.run(
            [sys.executable, "-S", "-c", PLAIN],
            cwd=HERE.parents[1],
            capture_output=True,
            text=True,
            timeout=60,
        )
        for tried in ("reach guard.invalid", "reach 192.0.2.1", "run az"):
            self.assertIn(f"This test tried to {tried}.", ran.stdout, ran.stderr)


if __name__ == "__main__":
    unittest.main()
