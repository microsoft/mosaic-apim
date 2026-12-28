"""Keep `azd up` free of prompts on a new environment.

`azd up` resolves the Bicep parameters before it runs the preprovision hook. It prompts for every
parameter that has no Bicep default and whose parameters-file value is empty at that point.
"""

import json
import re
import sys
import unittest
from pathlib import Path

# So that this file can be run on its own too.
sys.path.append(str(Path(__file__).resolve().parents[2]))
import scripts.tests  # noqa: F401 - keeps these tests on this computer

ROOT = Path(__file__).resolve().parents[2]
HOOK_PARAMETERS = {
    "tenantId": "MOSAIC_TENANT_ID",
    "apiAppClientId": "MOSAIC_API_CLIENT_ID",
    "apiServicePrincipalObjectId": "MOSAIC_API_SERVICE_PRINCIPAL_OBJECT_ID",
    "spaAppClientId": "MOSAIC_SPA_CLIENT_ID",
    "portalAppClientId": "MOSAIC_PORTAL_CLIENT_ID",
    "apiApplicationIdUri": "MOSAIC_API_APPLICATION_ID_URI",
    "apiScope": "MOSAIC_API_SCOPE",
}
# Set by `azd env new` and the documented `azd env set` steps, before `azd up`.
SET_BEFORE_UP = {"AZURE_ENV_NAME", "AZURE_LOCATION"}


class AzdParameterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.template = (ROOT / "infra" / "main.bicep").read_text(encoding="utf-8")
        parameters = json.loads((ROOT / "infra" / "main.parameters.json").read_text())
        cls.values = {name: item["value"] for name, item in parameters["parameters"].items()}
        cls.defaults = {
            match["name"]: match["default"]
            for match in re.finditer(
                r"^param (?P<name>\w+) \w+(?: = (?P<default>.+))?$", cls.template, re.MULTILINE
            )
        }

    def resolved_before_hook(self, name: str) -> bool:
        match = re.fullmatch(r"\$\{(\w+)(?:=(.*))?\}", self.values.get(name, ""))
        return bool(match and (match[1] in SET_BEFORE_UP or match[2]))

    def test_new_environment_has_nothing_to_prompt_for(self) -> None:
        self.assertLessEqual({"environmentName", *HOOK_PARAMETERS}, self.defaults.keys())
        prompted = [
            name
            for name, default in self.defaults.items()
            if default is None and not self.resolved_before_hook(name)
        ]
        self.assertEqual(prompted, [])

    def test_hook_parameters_default_to_empty_and_are_guarded(self) -> None:
        after_parameters = self.template.split("var missingIdentityHint", 1)[1]
        for name in HOOK_PARAMETERS:
            with self.subTest(parameter=name):
                self.assertEqual(self.defaults[name], "''")
                guarded = f"required{name[0].upper()}{name[1:]}"
                guard = (
                    f"var {guarded} = empty({name}) ? "
                    f"fail('{name} ${{missingIdentityHint}}') : {name}\n"
                )
                self.assertIn(guard, after_parameters)
                rest = after_parameters.replace(guard, "")
                self.assertRegex(rest, rf"[:=,] {guarded}\b")
                # Every use goes through the guard, so an empty value cannot be deployed.
                self.assertNotRegex(rest, rf"\b{name}\b(?!:)")

    def test_guard_message_says_how_to_recover(self) -> None:
        hint = re.search(r"^var missingIdentityHint = (.+)$", self.template, re.MULTILINE)
        assert hint is not None
        for text in ("preprovision hook", "azd hooks run preprovision", "azd provision"):
            self.assertIn(text, hint[1])

    def test_preprovision_hook_sets_every_guarded_parameter(self) -> None:
        source = (ROOT / "scripts" / "mosaic_entra.py").read_text(encoding="utf-8")
        hook = source.split("def preprovision(", 1)[1].split("\ndef ", 1)[0]
        for name, variable in HOOK_PARAMETERS.items():
            with self.subTest(parameter=name):
                self.assertEqual(self.values[name], f"${{{variable}}}")
                self.assertIn(f'set_azd_env(runner, "{variable}"', hook)


if __name__ == "__main__":
    unittest.main()
