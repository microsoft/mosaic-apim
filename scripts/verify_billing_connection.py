"""Check one AWS or Google billing connection of a deployed MOSAIC, and report what it showed.

It asks MOSAIC and nobody else: MOSAIC's API signs in to AWS or Google with its own identity, which
is what has to be shown. So it needs no key, and takes only the connection's ID.

Without ``--run`` it only reads what MOSAIC has saved. Each ``--run`` step reaches the provider:

- ``--run check`` signs in and looks for the export. AWS counts a few requests. Google does a dry
  run.
- ``--run month`` does that, then fetches one month as a draft. Google may charge for one query, up
  to the connection's limit. Nothing is published, whatever the draft holds.

**The new draft replaces one that's waiting for review** for the same connection and month. The
mappings saved on that one can't be edited or published any more. So ``--run month`` stops, before it
reaches the provider, if there is one. Publish it first, or add ``--replace-draft``.

The report has figures, the names of public models, and codes from the lists below. It has no name of
an account, a bucket, a table or a role, and no message, because a message can repeat one. A code
that isn't listed is given as ``notListed``, and a model named after a resource of yours as "a model
of your own". Read those on the page in MOSAIC. The amounts are your own spend, so decide who sees
the file.
"""

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.verify_model_access import ADMIN_CONTROL_TOKEN, VerificationFailed, https_origin

BILLING = "/api/v1/pricing/billing"
POLLS = 40
POLL_SECONDS = 15.0
# What a failed step may say about itself. MOSAIC's details can hold any text under these names, such
# as a network error that names a bucket's address. So only a value listed here is repeated.
OTHER = "notListed"
CODES = {
    "stage": {
        "entraToken", "stsTokenExchange", "serviceAccountImpersonation", "serviceAccountJwtExchange",
    },
    "reason": {
        # MOSAIC's own
        "audienceIsEntraTokenExchange", "bedrockRuntimeKeyRejected", "billingAudienceInvalid",
        "billingAudienceMissing", "bytesBilledLimitExceeded", "credentialAddressRefused",
        "entraTokenUnreadable", "entraTokenVersion", "externalIdUnsupportedForWebIdentity",
        "noBillingData", "roleInUse", "serviceAccountsDiffer",
        # Google's. See https://docs.cloud.google.com/bigquery/docs/error-messages
        "accessDenied", "backendError", "billingNotEnabled", "forbidden", "internalError", "invalid",
        "invalidQuery", "notFound", "quotaExceeded", "rateLimitExceeded", "resourcesExceeded",
        "responseTooLarge", "stopped", "tableUnavailable", "timeout", "unauthorized",
    },
    "awsErrorCode": {
        "AccessDenied", "AuthorizationHeaderMalformed", "ExpiredToken", "ExpiredTokenException",
        "IDPCommunicationError", "IDPRejectedClaim", "InternalError", "InvalidAccessKeyId",
        "InvalidIdentityToken", "InvalidRequest", "InvalidToken", "NoSuchBucket", "NoSuchKey",
        "PermanentRedirect", "RegionDisabledException", "RequestTimeTooSkewed", "RequestTimeout",
        "ServiceUnavailable", "SignatureDoesNotMatch", "SlowDown", "TemporaryRedirect", "Throttling",
        "ValidationError",
    },
    "setting": {"MOSAIC_BILLING_FEDERATION_AUDIENCE"},
}
STATUSES = ("status", "httpStatus")
# What MOSAIC puts for an answer from AWS that has no code.
HTTP_CODE = re.compile(r"HTTP\d{3}")
# One of these has to be there to show that a count or a price was read. A total alone doesn't.
COUNTS_AND_PRICES = (
    "inputTokens", "cachedInputTokens", "cacheWriteTokens", "outputTokens", "ptuHours",
    "inputPerMillion", "cachedInputPerMillion", "outputPerMillion", "ptuHourly",
)
FIGURES = (*COUNTS_AND_PRICES, "totalEligibleCostUsd", "publishable")


class NotShown(Exception):
    """Something this run had to show, and didn't."""

    def __init__(self, message: str, **codes: Any) -> None:
        super().__init__(message)
        self.codes = codes


def codes_of(details: object) -> dict[str, Any]:
    if not isinstance(details, dict):
        return {}
    return {
        **{
            name: value if value in listed or HTTP_CODE.fullmatch(value) else OTHER
            for name, listed in CODES.items() if isinstance(value := details.get(name), str)
        },
        **{name: details[name] for name in STATUSES if type(details.get(name)) is int},
    }


def model_name(rate: dict[str, Any]) -> str:
    """The model, unless its name was taken from a resource of the customer's own.

    MOSAIC does that for Google when the bill's own description names no model it knows. A public
    model's resource is under ``publishers/``.
    """

    own = re.compile(rf"(?:^|/)models/{re.escape(rate['model'])}(?![A-Za-z0-9._-])", re.IGNORECASE)
    for field in ("sourceResourceName", "sourceResourceId"):
        resource = rate.get(field) or ""
        if own.search(resource) and "publishers/" not in resource:
            return "a model of your own"
    return str(rate["model"])


class Mosaic:
    """The few requests this script can make. None of them can publish or change a connection."""

    def __init__(self, client: httpx.Client, origin: str, token: str) -> None:
        self._client = client
        self._origin = origin
        self._headers = {"Authorization": f"Bearer {token}"}

    def _ask(self, method: str, path: str, what: str, body: object = None) -> Any:
        try:
            response = self._client.request(
                method, f"{self._origin}{BILLING}{path}", headers=self._headers, json=body,
                follow_redirects=False,
            )
        except httpx.HTTPError as error:
            raise NotShown(
                f"MOSAIC couldn't be reached to {what} ({type(error).__name__})."
            ) from None
        if response.status_code not in (200, 201):
            try:
                answer = response.json()
            except ValueError:
                answer = {}
            details = answer.get("details") if isinstance(answer, dict) else None
            raise NotShown(
                f"MOSAIC answered HTTP {response.status_code} when asked to {what}.",
                httpStatus=response.status_code, codes=codes_of(details),
            )
        return response.json()

    def connection(self, identifier: str) -> dict[str, Any]:
        found: dict[str, Any] = self._ask(
            "GET", f"/connections/{quote(identifier, safe='')}", "show the connection"
        )
        return found

    def check(self, identifier: str) -> dict[str, Any]:
        result: dict[str, Any] = self._ask(
            "POST", f"/connections/{quote(identifier, safe='')}/check", "check access"
        )
        return result

    def waiting(self, identifier: str, month: str | None) -> list[str]:
        """The months with a draft that a fetch would replace. Without a month, it can be any."""

        runs: list[dict[str, Any]] = self._ask(
            "GET", f"/runs?connectionId={quote(identifier, safe='')}", "list the connection's drafts"
        )
        return sorted({
            run["sourceMonth"] for run in runs
            if run["status"] == "readyForReview" and month in (None, run["sourceMonth"])
        })

    def fetch(self, identifier: str, month: str | None) -> dict[str, Any]:
        run: dict[str, Any] = self._ask(
            "POST", f"/connections/{quote(identifier, safe='')}/runs", "fetch the month",
            {"sourceMonth": month} if month else {},
        )
        return run

    def poll(self, run_id: str) -> dict[str, Any]:
        path = f"/runs/{quote(run_id, safe='')}"
        try:
            run: dict[str, Any] = self._ask("POST", f"{path}/poll", "look at the fetch")
        except NotShown as error:
            # MOSAIC's own worker is looking at the same moment.
            if error.codes.get("httpStatus") != 409:
                raise
            run = self._ask("GET", path, "look at the fetch")
        return run


def month_figures(run: dict[str, Any]) -> dict[str, Any]:
    left_out: Counter[str] = Counter()
    left_out_usd: Counter[str] = Counter()
    for item in run.get("evidenceItems", []):
        # A row that counts can have an amount left out of it, such as one of Google's credits.
        whole = item.get("usageCategory") == "excluded"
        if whole or item.get("excludedReason"):
            reason = item.get("excludedReason") or "noReasonGiven"
            left_out[reason] += item.get("rowCount", 1) if whole else 0
            left_out_usd[reason] += item.get("excludedCostUsd", 0.0)
    return {
        "status": run["status"],
        "sourceMonth": run["sourceMonth"],
        "rows": {name: run[f"{name}RowCount"] for name in ("raw", "eligible", "excluded")},
        "usd": {
            "eligible": run["totalEligibleCostUsd"], "excluded": run["totalExcludedCostUsd"]
        },
        "models": [
            {
                "model": model_name(rate),
                **{name: rate[name] for name in ("serviceTier", "routingMode") if rate.get(name)},
                **{name: rate[name] for name in FIGURES if rate.get(name) is not None},
            }
            for rate in run.get("candidates", [])
        ],
        "leftOut": [
            {"reason": reason, "rows": rows, "usd": round(left_out_usd[reason], 4)}
            for reason, rows in sorted(left_out.items())
        ],
        "issues": dict(sorted(Counter(
            f"{issue['severity']}:{issue['code']}" for issue in run.get("issues", [])
        ).items())),
    }


def verify(
    mosaic: Mosaic, identifier: str, step: str | None, month: str | None, report: dict[str, Any],
    *, replace_draft: bool = False, wait: Callable[[float], None] = time.sleep,
) -> None:
    """Fill in ``report`` as far as it gets. Raises ``NotShown`` where it stops."""

    connection = mosaic.connection(identifier)
    report["provider"] = connection["provider"]
    if connection["provider"] not in ("aws", "gcp"):
        raise NotShown("This is for a connection to AWS or Google.")
    if connection.get("hasStoredSecret"):
        raise NotShown(
            "This connection has a stored credential, so it can't show that MOSAIC signs in "
            "without one. Remove it from the connection first."
        )
    report["savedStatus"] = connection["status"]
    if step is None:
        return
    if step == "month" and not replace_draft and (months := mosaic.waiting(identifier, month)):
        raise NotShown(
            "A draft is waiting for review, and a new fetch of its month would replace it. What was "
            "mapped on it couldn't be edited or published any more. Publish it first, name another "
            "month, or add --replace-draft.", draftMonths=months,
        )
    result = mosaic.check(identifier)
    report["check"] = {
        "status": result["status"],
        "monthsFound": len(result.get("supportedSourceMonths", [])),
    }
    if result["status"] != "ready":
        report["check"]["codes"] = codes_of(result.get("details"))
    if result["status"] != "ready":
        raise NotShown("MOSAIC couldn't read the export. The connection's page in MOSAIC says why.")
    if step == "check":
        return
    run = mosaic.fetch(identifier, month)
    for _ in range(POLLS):
        if run["status"] not in ("queued", "running"):
            break
        wait(POLL_SECONDS)
        run = mosaic.poll(run["id"])
    report["month"] = month_figures(run)
    if run["status"] != "readyForReview":
        raise NotShown("The month didn't become a draft. Its page in MOSAIC says why.")
    if not any(model.get(name) for model in report["month"]["models"] for name in COUNTS_AND_PRICES):
        raise NotShown("The month was read, and it has no model with a price or a count.")


def main(
    argv: list[str] | None = None, *, client: httpx.Client | None = None,
    wait: Callable[[float], None] = time.sleep,
) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--api-base-url", required=True, help="MOSAIC API origin, without /api/v1")
    parser.add_argument("--connection-id", required=True, help="The billing connection's ID")
    parser.add_argument("--run", choices=("check", "month"), help="Reach the provider. See above")
    parser.add_argument("--source-month", help="YYYY-MM, with --run month. Default: the last one")
    parser.add_argument(
        "--replace-draft", action="store_true",
        help="With --run month, go on though a draft is waiting for review. The new one replaces it",
    )
    parser.add_argument("--report", type=Path, required=True, help="Where to write the report")
    args = parser.parse_args(argv)
    # As MOSAIC reads it, so that the look for a waiting draft and the fetch are for the same month.
    month = (args.source_month or "").strip() or None
    if month and args.run != "month":
        parser.error("--source-month needs --run month")
    if args.replace_draft and args.run != "month":
        parser.error("--replace-draft needs --run month")
    try:
        origin = https_origin(args.api_base_url)
    except VerificationFailed as error:
        parser.error(str(error))
    token = os.environ.get(ADMIN_CONTROL_TOKEN, "").strip()
    if not token:
        parser.error(f"put an administrator's token for MOSAIC's API in {ADMIN_CONTROL_TOKEN}")

    report: dict[str, Any] = {
        "schemaVersion": 1, "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "step": args.run or "read", "shown": False,
    }
    code = 0
    with client or httpx.Client(timeout=120, follow_redirects=False) as http:
        try:
            verify(
                Mosaic(http, origin, token), args.connection_id, args.run, month,
                report, replace_draft=args.replace_draft, wait=wait,
            )
            report["shown"] = args.run is not None
        except NotShown as error:
            report["stopped"] = {"why": str(error), **error.codes}
            code = 1
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    if args.run is None and code == 0:
        print("Nothing was asked of AWS or Google. Add --run check to try the sign-in.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
