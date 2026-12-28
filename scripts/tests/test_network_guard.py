"""The script tests share the API tests' guard, so none of them can reach a real address."""

import unittest
import urllib.request

import scripts.tests


@unittest.skipUnless(scripts.tests.OFFLINE, "This Python lacks the packages the guard needs")
class NetworkGuardTests(unittest.TestCase):
    def test_a_call_to_another_computer_is_refused(self) -> None:
        # Reserved, so that nothing answers there even if the guard is broken.
        with self.assertRaisesRegex(BaseException, r"tried to reach guard\.invalid\."):
            urllib.request.urlopen("https://guard.invalid/", timeout=2)


if __name__ == "__main__":
    unittest.main()
