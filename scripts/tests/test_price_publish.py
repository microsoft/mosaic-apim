"""Publishing signs one new version, with a trusted key, only where a person has to approve it."""

import contextlib
import io
import json
import re
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from mosaic_api.signed_prices import (
    PriceRelease,
    SignedPackageError,
    key_id,
    open_signed_package,
    parse_trusted_keys,
)

import scripts.tests  # noqa: F401 - keeps these tests on this computer
from scripts import price_publish
from scripts.price_publish import PublishError
from scripts.price_seed import REPO_ROOT

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "publish-prices.yml"
COMMIT = "c" * 40
NOW = datetime(2026, 12, 14, 8, 30, 15, 250, tzinfo=UTC)
# Made for this run, and never written anywhere.
KEY = rsa.generate_private_key(public_exponent=65537, key_size=3072)
KEYS = {key_id(KEY.public_key()): KEY.public_key()}


def _pem(key: Any) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")


class PricePublishTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.feed = self.root / "feed"
        self.feed.mkdir()
        self.release, self.payload = price_publish.load_release()

    def sign(self, release: PriceRelease | None = None, **changes: Any) -> bytes:
        options: dict[str, Any] = {"key": KEY, "keys": KEYS, "commit": COMMIT, "now": NOW}
        return price_publish.sign(release or self.release, self.payload, **options | changes)

    def publish(self, release: PriceRelease | None = None) -> str:
        data = self.sign(release)
        name = price_publish.file_name(open_signed_package(data, KEYS).manifest)
        (self.feed / name).write_bytes(data)
        return name

    def next_release(self, step: int = 1) -> PriceRelease:
        return self.release.model_copy(update={"revision": self.release.revision + step})

    def run_command(self, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
            patch.object(price_publish, "trusted_keys", return_value=KEYS),
            patch.dict("os.environ", {price_publish.KEY_VARIABLE: _pem(KEY)}),
        ):
            return price_publish.main(arguments), output.getvalue()

    def test_a_signed_package_is_one_an_installation_accepts(self) -> None:
        signed = open_signed_package(self.sign(), KEYS)
        self.assertEqual(signed.payload, self.payload)
        self.assertEqual(signed.manifest.source_commit, COMMIT)
        self.assertEqual(
            price_publish.file_name(signed.manifest),
            f"mosaic-prices-{self.release.revision}-20261214.json",
        )

    def test_a_key_mosaic_does_not_trust_signs_nothing(self) -> None:
        with self.assertRaisesRegex(PublishError, "doesn't trust"):
            self.sign(keys={})

    def test_the_signed_package_has_to_be_this_version(self) -> None:
        with self.assertRaisesRegex(PublishError, "isn't the version"):
            price_publish.verify(self.sign(), self.next_release(), KEYS)
        with self.assertRaises(SignedPackageError):
            price_publish.verify(self.sign().replace(b"A", b"B", 1), self.release, KEYS)

    def test_a_version_is_published_once_and_never_goes_down(self) -> None:
        self.assertTrue(price_publish.needs_publishing(self.release, self.feed, KEYS))
        self.publish()
        self.assertFalse(price_publish.needs_publishing(self.release, self.feed, KEYS))
        self.assertTrue(price_publish.needs_publishing(self.next_release(), self.feed, KEYS))
        changed = self.release.model_copy(update={"sha256": "0" * 64})
        with self.assertRaisesRegex(PublishError, "different prices"):
            price_publish.needs_publishing(changed, self.feed, KEYS)
        self.publish(self.next_release(9))
        with self.assertRaisesRegex(PublishError, "already published, so"):
            price_publish.needs_publishing(self.next_release(8), self.feed, KEYS)

    def test_the_environment_has_to_ask_a_person_and_allow_only_main(self) -> None:
        environment = {
            "name": "price-publishing",
            "can_admins_bypass": False,
            "protection_rules": [
                {"type": "branch_policy"},
                {"type": "required_reviewers", "reviewers": [{"type": "User"}]},
            ],
            "deployment_branch_policy": {
                "protected_branches": False,
                "custom_branch_policies": True,
            },
        }
        main = {"branch_policies": [{"name": "main", "type": "branch"}]}
        self.assertEqual(price_publish.check_environment(environment, main), [])
        self.assertEqual(
            len(price_publish.check_environment(environment | {"can_admins_bypass": True}, main)), 1
        )
        reviewers = {"type": "required_reviewers", "reviewers": []}
        protected = {"protected_branches": True, "custom_branch_policies": False}
        for changed, branches in (
            ({}, main),
            (environment | {"name": "other"}, main),
            (environment | {"protection_rules": []}, main),
            (environment | {"protection_rules": [reviewers]}, main),
            (environment | {"deployment_branch_policy": None}, main),
            (environment | {"deployment_branch_policy": protected}, main),
            (environment, {"branch_policies": []}),
            (environment, {"branch_policies": [{"name": "*", "type": "branch"}]}),
            (environment, {"branch_policies": [{"name": "main", "type": "tag"}]}),
            (environment, {"branch_policies": [*main["branch_policies"], {"name": "x"}]}),
        ):
            with self.assertRaises(PublishError):
                price_publish.check_environment(changed, branches)

    def test_a_broken_key_is_never_quoted(self) -> None:
        for pem in ("", "secret-looking-text", _pem(ec.generate_private_key(ec.SECP256R1()))):
            with self.assertRaises(PublishError) as caught:
                price_publish.private_key(pem)
            self.assertNotIn("secret-looking-text", str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)

    def test_a_new_key_is_written_only_where_asked_and_only_the_public_half_is_shown(self) -> None:
        path = self.root / "new-key.pem"
        code, output = self.run_command("generate-key", "--private-key", str(path))
        self.assertEqual(code, 0)
        private = path.read_text(encoding="ascii")
        self.assertNotIn("PRIVATE", output)
        self.assertNotIn(private.splitlines()[1], output)
        trusted = parse_trusted_keys(output)
        self.assertEqual(
            list(trusted), [key_id(price_publish.private_key(private).public_key())]
        )
        self.assertGreaterEqual(next(iter(trusted.values())).key_size, 4096)
        # A second run keeps the first key.
        self.assertEqual(self.run_command("generate-key", "--private-key", str(path))[0], 1)
        self.assertEqual(path.read_text(encoding="ascii"), private)
        inside = REPO_ROOT / "price-key-test.pem"
        self.assertEqual(self.run_command("generate-key", "--private-key", str(inside))[0], 1)
        self.assertFalse(inside.exists())

    def test_the_commands_publish_in_the_order_the_workflow_runs_them(self) -> None:
        output, summary = self.root / "output", self.root / "summary"
        prepare = ("prepare", "--feed", str(self.feed), "--output", str(output))
        prepare += ("--summary", str(summary))
        self.assertEqual(self.run_command(*prepare)[0], 0)
        self.assertEqual(output.read_text(encoding="utf-8"), "publish=true\n")
        self.assertIn(self.release.sha256, summary.read_text(encoding="utf-8"))

        signed = self.root / "signed.json"
        code, _ = self.run_command("sign", "--commit", COMMIT, "--output", str(signed))
        self.assertEqual(code, 0)
        verify = ("verify", str(signed), "--feed", str(self.feed))
        code, name = self.run_command(*verify)
        self.assertEqual(code, 0)
        (self.feed / name.strip()).write_bytes(signed.read_bytes())
        latest = self.feed / "latest.json"
        pointer = ("pointer", "--commit", COMMIT, "--name", name.strip(), "--output", str(latest))
        self.assertEqual(self.run_command(*pointer)[0], 0)
        self.assertEqual(
            json.loads(latest.read_text(encoding="utf-8")),
            {"commit": COMMIT, "filename": name.strip()},
        )

        # The same version again: nothing to do, and a run that waited too long publishes nothing.
        self.assertEqual(self.run_command(*prepare)[0], 0)
        self.assertTrue(output.read_text(encoding="utf-8").endswith("publish=false\n"))
        self.assertEqual(self.run_command(*verify)[0], 1)

    def test_nothing_is_published_before_a_key_is_trusted(self) -> None:
        output = self.root / "output"
        with (
            patch.object(price_publish, "trusted_keys", return_value={}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            arguments = ["prepare", "--feed", str(self.feed), "--output", str(output)]
            code = price_publish.main([*arguments, "--summary", str(self.root / "summary")])
        self.assertEqual((code, output.read_text(encoding="utf-8")), (0, "publish=false\n"))

    def test_a_replaced_key_can_publish_after_the_old_one_is_removed(self) -> None:
        old = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        old_keys = {key_id(old.public_key()): old.public_key()}
        data = self.sign(key=old, keys=old_keys)
        name = price_publish.file_name(open_signed_package(data, old_keys).manifest)
        (self.feed / name).write_bytes(data)
        # The same version again would leave two packages with one number, so a person raises it.
        with self.assertRaisesRegex(PublishError, "can't verify it.*Raise"):
            price_publish.needs_publishing(self.release, self.feed, KEYS)
        self.assertTrue(price_publish.needs_publishing(self.next_release(), self.feed, KEYS))
        text = price_publish.summary(self.next_release(), self.payload, self.feed, KEYS)
        self.assertIn(f"can't be compared with version {self.release.revision}", text)
        self.assertNotIn("| Model |", text)
        self.assertNotIn("first version", text)

    def test_a_published_package_that_was_changed_still_stops_everything(self) -> None:
        name = self.publish()
        package = json.loads((self.feed / name).read_bytes())
        package["signature"] = package["signature"][:-8] + "AAAAAA=="
        (self.feed / name).write_text(json.dumps(package), encoding="utf-8")
        with self.assertRaises(SignedPackageError):
            price_publish.summary(self.next_release(), self.payload, self.feed, KEYS)

    def test_the_summary_lists_what_changed_since_the_last_version(self) -> None:
        self.publish()
        package = json.loads(self.payload)
        price = next(
            item for item in package["priceList"]["prices"] if "inputPerMillion" in item
        )
        price["inputPerMillion"] = 123.45
        text = price_publish.summary(
            self.next_release(), json.dumps(package).encode(), self.feed, KEYS
        )
        self.assertIn(f"Changes since version {self.release.revision}", text)
        self.assertIn("123.45", text)


class PublishWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.workflow = yaml.safe_load(self.text)
        self.steps = [
            (name, step) for name, job in self.workflow["jobs"].items() for step in job["steps"]
        ]

    def test_only_main_can_start_it(self) -> None:
        # YAML reads the key ``on`` as true.
        triggers = self.workflow[True]
        self.assertEqual(set(triggers), {"push", "workflow_dispatch"})
        self.assertEqual(triggers["push"]["branches"], ["main"])
        for job in self.workflow["jobs"].values():
            self.assertIn("github.ref == 'refs/heads/main'", job["if"])

    def test_each_job_holds_only_the_access_it_needs(self) -> None:
        self.assertEqual(self.workflow["permissions"], {})
        jobs = self.workflow["jobs"]
        self.assertEqual(jobs["prepare"]["permissions"], {"contents": "read", "actions": "read"})
        self.assertEqual(jobs["publish"]["permissions"], {"contents": "write"})
        self.assertNotIn("environment", jobs["prepare"])
        self.assertEqual(jobs["publish"]["environment"], price_publish.ENVIRONMENT)
        self.assertEqual(jobs["publish"]["needs"], "prepare")

    def test_the_key_reaches_only_the_step_that_signs(self) -> None:
        holders = [step for _, step in self.steps if "secrets." in json.dumps(step)]
        self.assertEqual([step["name"] for step in holders], ["Sign"])
        self.assertEqual(list(holders[0]["env"]), [price_publish.KEY_VARIABLE])
        self.assertEqual(self.text.count("secrets."), 1)

    def test_actions_are_pinned_and_scripts_take_no_input_from_expressions(self) -> None:
        for _, step in self.steps:
            if "uses" in step:
                self.assertRegex(step["uses"], r"@[a-f0-9]{40}$")
            if "checkout" in step.get("uses", ""):
                self.assertIs(step["with"]["persist-credentials"], False)
            self.assertNotIn("${{", step.get("run", ""))
        self.assertNotIn("github.event", self.text)
        self.assertIsNone(re.search(r"push[^\n]*(--force|\s\+)", self.text))


if __name__ == "__main__":
    unittest.main()
