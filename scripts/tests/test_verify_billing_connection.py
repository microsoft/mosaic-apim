"""The live check of a billing connection: what it asks for, and what its report leaves out."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import httpx

import scripts.tests  # noqa: F401 - keeps these tests on this computer
from scripts import verify_billing_connection as script

TOKEN = "fictional-administrator-token"
# Each of these names something of the customer's. None may be in a report or on the screen.
NAMES = (
    "123456789012", "contoso-cur-exports", "mosaic-billing-reader", "contoso-finops",
    "conn-secret-name", "billing_export", "arn:aws",
)
CONNECTION = {
    "id": "billconn_1", "name": "conn-secret-name", "provider": "aws", "status": "untested",
    "awsRoleArn": "arn:aws:iam::123456789012:role/mosaic-billing-reader",
    "awsCurBucket": "contoso-cur-exports", "hasStoredSecret": False,
}
READY = {
    "status": "ready", "message": "Verified s3://contoso-cur-exports",
    "supportedSourceMonths": ["2026-11", "2026-10"],
    "details": {"bucket": "contoso-cur-exports", "roleArn": CONNECTION["awsRoleArn"]},
}
RUN = {
    "id": "billrun_1", "status": "readyForReview", "sourceMonth": "2026-11",
    "statusMessage": "Read s3://contoso-cur-exports", "sourceScope": "s3://contoso-cur-exports",
    "rawRowCount": 12, "eligibleRowCount": 9, "excludedRowCount": 3,
    "totalEligibleCostUsd": 4.5, "totalExcludedCostUsd": 0.5,
    "candidates": [{
        "model": "anthropic.claude-example", "serviceTier": "Standard", "inputTokens": 1000.0,
        "inputPerMillion": 3.0, "outputTokens": None, "publishable": True,
        "totalEligibleCostUsd": 4.5, "sourceAccountId": "123456789012",
        "sourceResourceName": "contoso-finops",
    }],
    "evidenceItems": [
        {"usageCategory": "excluded", "excludedReason": "lineItemType:Tax", "rowCount": 2,
         "excludedCostUsd": 0.3},
        {"usageCategory": "excluded", "excludedReason": "nonModelService", "rowCount": 1,
         "excludedCostUsd": 0.2},
        {"usageCategory": "inputTokens", "excludedReason": None, "rowCount": 9,
         "sourceAccountId": "123456789012"},
    ],
    "issues": [{"code": "outsideSourceMonth", "severity": "warning", "message": "billing_export"}],
}


class VerifyBillingConnectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.asked: list[tuple[str, str, Any]] = []
        self.connection: dict[str, Any] = dict(CONNECTION)
        self.check: dict[str, Any] = dict(READY)
        self.drafts: list[dict[str, Any]] = []
        self.runs: list[httpx.Response] = [httpx.Response(201, json=RUN)]
        self.waited: list[float] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.headers["Authorization"], f"Bearer {TOKEN}")
        path = request.url.path.removeprefix("/api/v1/pricing/billing")
        body = json.loads(request.content) if request.content else None
        self.asked.append((request.method, path, body))
        if path == "/connections/billconn_1":
            return httpx.Response(200, json=self.connection)
        if path.endswith("/check"):
            return httpx.Response(200, json=self.check)
        if path == "/runs":
            self.assertEqual(request.url.params["connectionId"], "billconn_1")
            return httpx.Response(200, json=self.drafts)
        return self.runs.pop(0)

    def run_script(self, *arguments: str) -> tuple[int, dict[str, Any]]:
        screen = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            with (
                mock.patch.dict(os.environ, {script.ADMIN_CONTROL_TOKEN: TOKEN}),
                contextlib.redirect_stdout(screen),
            ):
                code = script.main(
                    ["--api-base-url", "https://mosaic.example.com", "--connection-id",
                     "billconn_1", "--report", str(path), *arguments],
                    client=httpx.Client(transport=httpx.MockTransport(self.answer)),
                    wait=self.waited.append,
                )
            text = path.read_text(encoding="utf-8")
        for name in (*NAMES, TOKEN):
            self.assertNotIn(name, text)
            self.assertNotIn(name, screen.getvalue())
        return code, json.loads(text)

    def test_without_run_it_only_reads_what_mosaic_saved(self) -> None:
        code, report = self.run_script()
        self.assertEqual((code, report["step"], report["shown"]), (0, "read", False))
        self.assertEqual(self.asked, [("GET", "/connections/billconn_1", None)])

    def test_check_signs_in_and_fetches_nothing(self) -> None:
        code, report = self.run_script("--run", "check")
        self.assertEqual((code, report["shown"]), (0, True))
        self.assertEqual(report["check"], {"status": "ready", "monthsFound": 2})
        self.assertEqual([item[:2] for item in self.asked], [
            ("GET", "/connections/billconn_1"), ("POST", "/connections/billconn_1/check"),
        ])

    def test_month_reports_figures_and_never_publishes(self) -> None:
        running = httpx.Response(201, json={**RUN, "status": "running"})
        busy = httpx.Response(409, json={"code": "conflict", "message": "busy", "details": {}})
        self.runs = [
            running, busy, httpx.Response(200, json={**RUN, "status": "running"}),
            httpx.Response(200, json=RUN),
        ]
        code, report = self.run_script("--run", "month", "--source-month", "2026-11")
        self.assertEqual((code, report["shown"], len(self.waited)), (0, True, 2))
        self.assertEqual([item[:2] for item in self.asked[3:]], [
            ("POST", "/connections/billconn_1/runs"), ("POST", "/runs/billrun_1/poll"),
            ("GET", "/runs/billrun_1"), ("POST", "/runs/billrun_1/poll"),
        ])
        self.assertEqual(self.asked[3][2], {"sourceMonth": "2026-11"})
        month = report["month"]
        self.assertEqual(month["rows"], {"raw": 12, "eligible": 9, "excluded": 3})
        self.assertEqual(month["usd"], {"eligible": 4.5, "excluded": 0.5})
        self.assertEqual(month["models"], [{
            "model": "anthropic.claude-example", "serviceTier": "Standard", "inputTokens": 1000.0,
            "inputPerMillion": 3.0, "totalEligibleCostUsd": 4.5, "publishable": True,
        }])
        self.assertEqual(month["leftOut"], [
            {"reason": "lineItemType:Tax", "rows": 2, "usd": 0.3},
            {"reason": "nonModelService", "rows": 1, "usd": 0.2},
        ])
        self.assertEqual(month["issues"], {"warning:outsideSourceMonth": 1})

    def test_a_refused_check_stops_there_and_gives_only_codes(self) -> None:
        self.check = {
            "status": "failed", "message": "arn:aws:iam::123456789012 refused",
            "details": {
                "awsErrorCode": "AccessDenied", "status": 403, "bucket": "contoso-cur-exports",
                "reason": "could not reach contoso-cur-exports.s3.amazonaws.com",
            },
        }
        code, report = self.run_script("--run", "month")
        self.assertEqual((code, report["shown"], len(self.asked)), (1, False, 3))
        self.assertEqual(report["check"], {
            "status": "failed", "monthsFound": 0,
            "codes": {"awsErrorCode": "AccessDenied", "reason": "notListed", "status": 403},
        })

    def test_a_code_that_isnt_listed_is_never_repeated(self) -> None:
        """Each of these is a name of the customer's that looks like a code."""

        for field in (*script.CODES, *script.STATUSES, "field"):
            for value in ("contoso-cur-exports", "contoso-cur-exports.s3.amazonaws.com",
                          "123456789012", "mosaic-billing-reader", "billing_export"):
                with self.subTest(field=field, value=value):
                    self.setUp()
                    self.check = {"status": "failed", "details": {field: value}}
                    _, report = self.run_script("--run", "check")
                    self.assertEqual(
                        report["check"]["codes"],
                        {field: "notListed"} if field in script.CODES else {},
                    )
        self.assertEqual(
            script.codes_of({"reason": "entraTokenVersion", "awsErrorCode": "HTTP503",
                             "stage": "stsTokenExchange", "httpStatus": 400, "status": True}),
            {"reason": "entraTokenVersion", "awsErrorCode": "HTTP503",
             "stage": "stsTokenExchange", "httpStatus": 400},
        )

    def test_a_model_named_after_a_resource_of_your_own_isnt_named(self) -> None:
        for model, field, resource, shown in (
            ("contoso-finops-tuned", "sourceResourceName",
             "//aiplatform.googleapis.com/projects/1/locations/us/models/contoso-finops-tuned", False),
            ("contoso-finops-tuned", "sourceResourceId", "models/contoso-finops-tuned@2", False),
            ("claude-example", "sourceResourceName",
             "projects/1/locations/us/publishers/anthropic/models/claude-example", True),
            ("claude-example", "sourceResourceId",
             "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-example", True),
        ):
            with self.subTest(resource=resource):
                self.setUp()
                rate = {"model": model, "inputTokens": 1.0, field: resource}
                self.runs = [httpx.Response(201, json={**RUN, "candidates": [rate]})]
                _, report = self.run_script("--run", "month")
                self.assertEqual(
                    report["month"]["models"][0]["model"], model if shown else "a model of your own"
                )

    def test_a_row_that_counts_isnt_counted_as_left_out(self) -> None:
        self.runs = [httpx.Response(201, json={**RUN, "evidenceItems": [
            {"usageCategory": "inputTokens", "excludedReason": "oneOffCredit", "rowCount": 9,
             "excludedCostUsd": 0.4},
            {"usageCategory": "excluded", "excludedReason": "costType:tax", "rowCount": 2,
             "excludedCostUsd": 0.1},
            {"usageCategory": "excluded", "rowCount": 1, "excludedCostUsd": 0.0},
        ]})]
        _, report = self.run_script("--run", "month")
        month = report["month"]
        self.assertEqual(month["leftOut"], [
            {"reason": "costType:tax", "rows": 2, "usd": 0.1},
            {"reason": "noReasonGiven", "rows": 1, "usd": 0.0},
            {"reason": "oneOffCredit", "rows": 0, "usd": 0.4},
        ])
        self.assertEqual(sum(item["rows"] for item in month["leftOut"]), month["rows"]["excluded"])

    def test_it_stops_before_replacing_a_draft_that_waits_for_review(self) -> None:
        def draft(month: str, status: str = "readyForReview") -> dict[str, Any]:
            return {"status": status, "sourceMonth": month, "connectionName": "conn-secret-name"}

        for drafts, arguments, stops in (
            ([draft("2026-11")], ["--source-month", "2026-11"], True),
            ([draft("2026-10")], ["--source-month", "2026-11"], False),
            ([draft("2026-11", "published")], ["--source-month", "2026-11"], False),
            # MOSAIC chooses the month then, so any draft could be the one.
            ([draft("2026-10")], [], True),
            ([draft("2026-11")], ["--source-month", "2026-11", "--replace-draft"], False),
        ):
            with self.subTest(drafts=drafts, arguments=arguments):
                self.setUp()
                self.drafts = drafts
                code, report = self.run_script("--run", "month", *arguments)
                self.assertEqual(code, int(stops))
                asked_provider = [item for item in self.asked if item[0] == "POST"]
                self.assertEqual(bool(asked_provider), not stops)
                if stops:
                    self.assertIn("replace", report["stopped"]["why"])
                    self.assertEqual(
                        report["stopped"]["draftMonths"], [drafts[0]["sourceMonth"]]
                    )

    def test_a_blank_or_padded_month_is_read_as_mosaic_reads_it(self) -> None:
        for given, waiting, body in (
            ("", "2026-10", {}), (" 2026-11 ", "2026-11", {"sourceMonth": "2026-11"}),
        ):
            with self.subTest(given=given):
                self.setUp()
                self.drafts = [{"status": "readyForReview", "sourceMonth": waiting}]
                code, report = self.run_script("--run", "month", "--source-month", given)
                self.assertEqual((code, report["stopped"]["draftMonths"]), (1, [waiting]))
                self.assertEqual([item for item in self.asked if item[0] == "POST"], [])
                self.setUp()
                code, _ = self.run_script("--run", "month", "--source-month", given)
                self.assertEqual((code, self.asked[-1]), (
                    0, ("POST", "/connections/billconn_1/runs", body),
                ))

    def test_a_refused_fetch_gives_only_codes(self) -> None:
        self.runs = [httpx.Response(403, json={
            "code": "upstream_authorization_error", "message": "contoso-finops denied",
            "details": {"stage": "stsTokenExchange", "bucket": "contoso-cur-exports"},
        })]
        code, report = self.run_script("--run", "month")
        self.assertEqual(code, 1)
        self.assertEqual(report["stopped"], {
            "why": "MOSAIC answered HTTP 403 when asked to fetch the month.",
            "httpStatus": 403, "codes": {"stage": "stsTokenExchange"},
        })

    def test_it_doesnt_count_what_shows_nothing(self) -> None:
        self.connection["hasStoredSecret"] = True
        code, report = self.run_script("--run", "check")
        self.assertEqual((code, len(self.asked)), (1, 1))
        self.assertIn("stored credential", report["stopped"]["why"])

        self.setUp()
        # Provisioned capacity gives a model, a total and neither a count nor a price.
        capacity = {
            "model": "anthropic.claude-example", "serviceTier": "ProvisionedThroughput",
            "publishable": False, "totalEligibleCostUsd": 40.0, "inputTokens": None,
        }
        for candidates, shown in (
            ([], False), ([capacity], False), ([{**capacity, "inputTokens": 0.0}], False),
            ([capacity, {"model": "anthropic.claude-example", "outputTokens": 5.0}], True),
            ([{"model": "anthropic.claude-example", "inputPerMillion": 3.0}], True),
        ):
            with self.subTest(candidates=candidates):
                self.setUp()
                self.runs = [httpx.Response(201, json={**RUN, "candidates": candidates})]
                code, report = self.run_script("--run", "month")
                self.assertEqual((code, report["shown"]), (int(not shown), shown))

    def test_the_token_goes_to_one_https_address_and_follows_no_redirect(self) -> None:
        def elsewhere(request: httpx.Request) -> httpx.Response:
            self.asked.append((request.method, request.url.host, None))
            return httpx.Response(307, headers={"Location": "https://elsewhere.example.com/"})

        with mock.patch.object(self, "answer", elsewhere):
            code, _ = self.run_script("--run", "check")
        self.assertEqual((code, self.asked), (1, [("GET", "mosaic.example.com", None)]))
        with mock.patch.dict(os.environ, {script.ADMIN_CONTROL_TOKEN: TOKEN}):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                script.main(["--api-base-url", "http://mosaic.example.com", "--connection-id",
                             "x", "--report", "x"])


if __name__ == "__main__":
    unittest.main()
