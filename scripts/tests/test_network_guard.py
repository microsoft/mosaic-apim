"""The script tests share the API tests' guard, so none of them can reach a real address."""

import ast
import socket
import subprocess
import sys
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

# So that this file can be run on its own too.
sys.path.append(str(Path(__file__).resolve().parents[2]))
import scripts.tests  # noqa: F401 - keeps these tests on this computer

HERE = Path(__file__).resolve().parent
IMPORT = "import scripts.tests"

# What the guard lets through ends in an error here, so nothing can leave this computer.
PLAIN = """
import importlib.util, socket, subprocess

def blocked(*args, **options):
    raise AssertionError(f"The guard let {args} through")

socket.gethostbyname = socket.socket.connect = subprocess.Popen.__init__ = blocked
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


def imports_the_guard(source: str) -> bool:
    """Whether a file really imports it at the top, and doesn't only mention it."""

    return any(
        isinstance(line, ast.Import) and "scripts.tests" in {module.name for module in line.names}
        for line in ast.parse(source).body
    )


class NetworkGuardTests(unittest.TestCase):
    def test_a_call_to_another_computer_is_refused(self) -> None:
        # Under the guard, so that a broken one can't look the name up. It's a reserved one too.
        blocked = mock.Mock(side_effect=AssertionError("The guard let this through"))
        with (
            mock.patch.object(socket.getaddrinfo, "__wrapped__", blocked),
            self.assertRaisesRegex(BaseException, r"tried to reach guard\.invalid\."),
        ):
            urllib.request.urlopen("https://guard.invalid/", timeout=2)

    def test_every_file_brings_the_guard_with_it(self) -> None:
        """``unittest discover`` without ``-t .`` doesn't import this folder's ``__init__.py``."""

        for file in sorted(HERE.glob("test_*.py")):
            with self.subTest(file.name):
                self.assertTrue(imports_the_guard(file.read_text("utf-8")), f"Add: {IMPORT}")

    def test_only_a_real_import_counts(self) -> None:
        self.assertTrue(imports_the_guard(f"import os\n{IMPORT}  # why\n"))
        self.assertFalse(imports_the_guard(f'TEXT = """\n{IMPORT}\n"""\n'))
        self.assertFalse(imports_the_guard(f"def later():\n    {IMPORT}\n"))

    def test_a_file_can_be_run_on_its_own(self) -> None:
        """The ones that need nothing else from ``scripts``, from any folder."""

        for name in ("azd_parameters", "shared_appearance", "spa_nginx"):
            with self.subTest(name):
                file = HERE / f"test_{name}.py"
                ran = subprocess.run(
                    [sys.executable, str(file)],
                    cwd=HERE.parent,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                self.assertEqual(ran.returncode, 0, ran.stderr)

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
