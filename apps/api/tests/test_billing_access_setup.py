"""The setup files for reading AWS and Google bills: what they grant, and that it's enough.

MOSAIC's own readers run against a pretend AWS and a pretend Google, which answer only what the
template's policies and the script's grants allow. Whether AWS and Google read those files the same
way can only be shown with real accounts.
"""

from __future__ import annotations

import base64
import gzip
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping
from copy import deepcopy
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs

import httpx
import pytest
import yaml
from azure.core.credentials import AccessToken
from azure.core.credentials_async import AsyncTokenCredential
from mosaic_api.billing_pricing import BillingAcquisitionRun, BillingConnection
from mosaic_api.integrations.billing_aws import AwsBillingConnector, _s3_permission_guidance
from mosaic_api.integrations.billing_gcp import GcpBillingConnector
from mosaic_api.integrations.entra_audiences import application_audience, is_entra_token_exchange

ROOT = Path(__file__).resolve().parents[3]
FOLDER = ROOT / "infra" / "billing-access"
SCRIPT = FOLDER / "gcp" / "setup.sh"
ENTRA_TENANT = "11111111-1111-4111-8111-111111111111"
IDENTITY = "22222222-2222-4222-8222-222222222222"
AUDIENCE = "api://33333333-3333-4333-8333-333333333333"
ACCOUNT = "111122223333"
BUCKET, EXPORT_FOLDER = "contoso-billing", "exports/mosaic"
KEY = f"arn:aws:kms:us-east-1:{ACCOUNT}:key/44444444-4444-4444-8444-444444444444"
ISSUER = f"sts.windows.net/{ENTRA_TENANT}/"
PROVIDER = f"arn:aws:iam::{ACCOUNT}:oidc-provider/{ISSUER}"


# -- AWS ---------------------------------------------------------------------------------------


class _Template(yaml.SafeLoader):
    """Reads CloudFormation's short forms, such as ``!Ref``, as ``{"Ref": ...}``."""


def _short_form(loader: _Template, suffix: str, node: yaml.Node) -> dict[str, Any]:
    name = suffix if suffix == "Ref" else f"Fn::{suffix}"
    if isinstance(node, yaml.ScalarNode):
        return {name: loader.construct_scalar(node)}
    assert isinstance(node, yaml.SequenceNode)
    return {name: loader.construct_sequence(node, deep=True)}


_Template.add_multi_constructor("!", _short_form)
TEMPLATE: dict[str, Any] = yaml.load(
    (FOLDER / "aws" / "mosaic-billing-reader.yaml").read_text(encoding="utf-8"), Loader=_Template
)
NOTHING = object()


class _Stack:
    """The template with its values filled in, for the few functions it uses."""

    def __init__(self, **values: str) -> None:
        self.values: dict[str, str] = {
            "AWS::Partition": "aws", "AWS::URLSuffix": "amazonaws.com",
            "EntraProvider": PROVIDER,
        }
        given = {
            "EntraTenantId": ENTRA_TENANT, "MosaicObjectId": IDENTITY, "Audience": AUDIENCE,
            "BucketName": BUCKET, "ExportFolder": EXPORT_FOLDER, **values,
        }
        for name, parameter in TEMPLATE["Parameters"].items():
            value = given.pop(name, parameter.get("Default"))
            assert value is not None, name
            if not re.fullmatch(parameter["AllowedPattern"], value):
                raise ValueError(name)
            self.values[name] = value
        assert given == {}
        self.resources = {
            name: self.fill(resource["Properties"])
            for name, resource in TEMPLATE["Resources"].items()
            if "Condition" not in resource or self.holds({"Condition": resource["Condition"]})
        }
        role = self.resources["BillingReader"]
        self.trust = json.loads(role["AssumeRolePolicyDocument"])["Statement"]
        [policy] = role["Policies"]
        self.permissions: list[dict[str, Any]] = policy["PolicyDocument"]["Statement"]

    def holds(self, condition: Any) -> bool:
        if "Condition" in condition:
            return self.holds(TEMPLATE["Conditions"][condition["Condition"]])
        if "Fn::Not" in condition:
            return not self.holds(condition["Fn::Not"][0])
        one, other = (self.fill(item) for item in condition["Fn::Equals"])
        return bool(one == other)

    def fill(self, value: Any) -> Any:
        if isinstance(value, list):
            return [item for item in map(self.fill, value) if item is not NOTHING]
        if not isinstance(value, dict):
            return value
        if "Ref" in value:
            return NOTHING if value["Ref"] == "AWS::NoValue" else self.values[value["Ref"]]
        if "Fn::If" in value:
            condition, yes, no = value["Fn::If"]
            return self.fill(yes if self.holds({"Condition": condition}) else no)
        if "Fn::Sub" in value:
            sub = value["Fn::Sub"]
            text, more = (sub, {}) if isinstance(sub, str) else sub
            names = {**self.values, **self.fill(more)}
            return re.sub(r"\$\{([^}]+)\}", lambda match: names[match[1]], text)
        assert not any(name.startswith("Fn::") for name in value), value
        return {name: self.fill(item) for name, item in value.items()}

    def lets_in(self, claims: Mapping[str, str]) -> bool:
        """Whether AWS would give a session for this token, by the role's trust policy."""

        # AWS compares ``azp`` when a token has one.
        audience = claims.get("azp") or claims["aud"]
        compared = {f"{ISSUER}:aud": audience, f"{ISSUER}:sub": claims["sub"]}
        return any(
            statement["Principal"] == {"Federated": f"arn:aws:iam::{ACCOUNT}:oidc-provider/"
                                       + claims["iss"].removeprefix("https://")}
            and statement["Condition"] == {"StringEquals": compared}
            for statement in self.trust
        )

    def allows(self, action: str, resource: str, **context: str) -> bool:
        def matches(condition: dict[str, Any]) -> bool:
            [(operator, keys)] = condition.items()
            assert operator == "StringLike"
            return all(
                any(
                    fnmatchcase(context.get(key.replace(":", "_"), "\0"), pattern)
                    for pattern in ([patterns] if isinstance(patterns, str) else patterns)
                )
                for key, patterns in keys.items()
            )

        return any(
            statement["Effect"] == "Allow" and statement["Action"] == action
            and fnmatchcase(resource, statement["Resource"])
            and ("Condition" not in statement or matches(statement["Condition"]))
            for statement in self.permissions
        )


def _claims(**changes: str) -> dict[str, str]:
    return {"iss": f"https://{ISSUER}", "aud": AUDIENCE, "sub": IDENTITY, **changes}


class _Entra:
    def __init__(self, claims: Mapping[str, str]) -> None:
        body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        self.token = f"header.{body}.signature"
        self.asked: list[str] = []

    async def get_token(self, *scopes: str, **_: Any) -> AccessToken:
        self.asked.extend(scopes)
        return AccessToken(self.token, 2_000_000_000)


class _Aws:
    """S3 and STS, which refuse whatever the template's policies don't allow."""

    ROWS = gzip.compress(
        b"line_item_usage_account_id,line_item_product_code,line_item_usage_type,"
        b"line_item_usage_start_date,line_item_usage_amount,pricing_unit,"
        b"line_item_line_item_type,line_item_currency_code,line_item_unblended_cost\n"
    )

    def __init__(self, stack: _Stack) -> None:
        self.stack = stack
        self.refused: list[str] = []
        # The paths AWS documents for a CUR 2.0 export that overwrites its files.
        self.data = f"{EXPORT_FOLDER}/bill/data/BILLING_PERIOD=2026-11/bill-00001.csv.gz"
        self.manifest = f"{EXPORT_FOLDER}/bill/metadata/BILLING_PERIOD=2026-11/bill-Manifest.json"
        # Another team's folder in the same bucket, whose name starts the same.
        self.beside = self.manifest.replace(EXPORT_FOLDER, f"{EXPORT_FOLDER}-other")
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.answer))

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.host.startswith("sts."):
            token = parse_qs(request.content.decode())["WebIdentityToken"][0].split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
            if not self.stack.lets_in(claims):
                return httpx.Response(403, text="<Error><Code>AccessDenied</Code></Error>")
            return httpx.Response(200, text=(
                "<R><Credentials><AccessKeyId>ASIAEXAMPLE</AccessKeyId><SecretAccessKey>s"
                "</SecretAccessKey><SessionToken>t</SessionToken></Credentials></R>"
            ))
        assert request.method == "GET"
        assert request.url.host == f"{BUCKET}.s3.us-east-1.amazonaws.com"
        key = request.url.path.lstrip("/")
        if request.url.params.get("list-type") == "2":
            allowed = self.stack.allows(
                "s3:ListBucket", f"arn:aws:s3:::{BUCKET}", s3_prefix=request.url.params["prefix"]
            )
        else:
            allowed = self.stack.allows("s3:GetObject", f"arn:aws:s3:::{BUCKET}/{key}")
        if not allowed:
            self.refused.append(str(request.url))
            return httpx.Response(403, text="<Error><Code>AccessDenied</Code></Error>")
        if not key:
            entries = "".join(
                f"<Contents><Key>{name}</Key><LastModified>2026-12-05T04:00:00Z</LastModified>"
                "<Size>9</Size></Contents>" for name in (self.data, self.manifest, self.beside)
                if name.startswith(request.url.params["prefix"])
            )
            return httpx.Response(200, text=f"<ListBucketResult>{entries}</ListBucketResult>")
        if key == self.manifest:
            return httpx.Response(200, json={
                "executionId": "one", "billingPeriod": "2026-11",
                "dataFiles": [f"s3://{BUCKET}/{self.data}"],
            })
        assert key == self.data
        return httpx.Response(200, content=self.ROWS)

    def reader(self, entra: _Entra) -> AwsBillingConnector:
        return AwsBillingConnector(
            azure_credential=cast(AsyncTokenCredential, entra), client=self.client,
            federation_audience=AUDIENCE,
        )


def _aws_connection() -> BillingConnection:
    return BillingConnection(
        id="aws", tenant_id="tenant", name="AWS", provider="aws", pricing_cloud="aws",
        aws_role_arn=f"arn:aws:iam::{ACCOUNT}:role/mosaic-billing-reader", aws_region="us-east-1",
        aws_cur_bucket=BUCKET, aws_cur_prefix=EXPORT_FOLDER, aws_export_name="bill",
    )


@pytest.mark.parametrize("more", [{}, {"KmsKeyArn": KEY}, {"ExistingProviderArn": PROVIDER}])
async def test_the_template_lets_mosaic_read_a_month(more: dict[str, str]) -> None:
    aws, entra = _Aws(_Stack(**more)), _Entra(_claims())
    connection = _aws_connection()
    check = await aws.reader(entra).check_access(connection)
    assert (check.status, check.supported_source_months) == ("ready", ["2026-11"])
    step = await aws.reader(entra).start_or_poll_acquisition(connection, BillingAcquisitionRun(
        id="run", tenant_id="tenant", provider="aws", pricing_cloud="aws",
        acquisition_kind="connected", source_month="2026-11",
    ))
    assert [part.content for part in step.parts] == [aws.ROWS]
    assert aws.refused == []
    assert set(entra.asked) == {f"{AUDIENCE}/.default"}


@pytest.mark.parametrize("changes", [
    {"sub": "55555555-5555-4555-8555-555555555555"},
    {"aud": "api://another"},
    {"iss": "https://sts.windows.net/66666666-6666-4666-8666-666666666666/"},
])
async def test_the_role_lets_nobody_else_in(changes: dict[str, str]) -> None:
    aws = _Aws(_Stack())
    check = await aws.reader(_Entra(_claims(**changes))).check_access(_aws_connection())
    assert check.status == "failed"
    assert check.details["awsErrorCode"] == "AccessDenied"


def test_the_role_refuses_a_version_2_token_by_itself() -> None:
    """MOSAIC never sends AWS one. The role doesn't rely on that."""

    stack = _Stack()
    assert stack.lets_in(_claims())
    assert not stack.lets_in(_claims(azp="the-client-id"))
    assert not stack.lets_in(_claims(
        iss=f"https://login.microsoftonline.com/{ENTRA_TENANT}/v2.0", azp="the-client-id",
        aud=AUDIENCE.removeprefix("api://"),
    ))


def test_the_role_can_read_one_folder_and_nothing_else() -> None:
    stack = _Stack(KmsKeyArn=KEY)
    bucket = f"arn:aws:s3:::{BUCKET}"
    assert stack.allows("s3:ListBucket", bucket, s3_prefix=f"{EXPORT_FOLDER}/")
    assert stack.allows("s3:GetObject", f"{bucket}/{EXPORT_FOLDER}/bill/data/x.csv.gz")
    assert stack.allows("kms:Decrypt", KEY, kms_ViaService="s3.eu-west-1.amazonaws.com")
    for action, resource, context in (
        ("s3:ListBucket", bucket, {}),
        ("s3:ListBucket", bucket, {"s3_prefix": ""}),
        ("s3:ListBucket", bucket, {"s3_prefix": "exports"}),
        # Without the slash, S3 would name the files of a folder beside it too.
        ("s3:ListBucket", bucket, {"s3_prefix": EXPORT_FOLDER}),
        ("s3:ListBucket", bucket, {"s3_prefix": f"{EXPORT_FOLDER}-other/"}),
        ("s3:ListBucket", "arn:aws:s3:::another", {"s3_prefix": f"{EXPORT_FOLDER}/"}),
        ("s3:GetObject", f"{bucket}/exports/other.csv", {}),
        ("s3:GetObject", f"{bucket}/{EXPORT_FOLDER}-other/x.csv", {}),
        ("s3:GetObject", f"arn:aws:s3:::another/{EXPORT_FOLDER}/x.csv", {}),
        ("kms:Decrypt", KEY, {}),
        ("kms:Decrypt", KEY, {"kms_ViaService": "dynamodb.us-east-1.amazonaws.com"}),
        ("kms:Decrypt", f"{KEY}5", {"kms_ViaService": "s3.us-east-1.amazonaws.com"}),
    ):
        assert not stack.allows(action, resource, **context), (action, resource, context)


def test_the_template_grants_reading_and_makes_no_key() -> None:
    for more, actions in (
        ({}, {"s3:ListBucket", "s3:GetObject"}),
        ({"KmsKeyArn": KEY}, {"s3:ListBucket", "s3:GetObject", "kms:Decrypt"}),
    ):
        stack = _Stack(**more)
        assert {statement["Action"] for statement in stack.permissions} == actions
        for statement in stack.permissions:
            assert statement["Resource"] not in ("*", "arn:aws:s3:::*")
        assert stack.resources["BillingReader"]["MaxSessionDuration"] == 3600
        assert [item["Action"] for item in stack.trust] == ["sts:AssumeRoleWithWebIdentity"]
        assert "ManagedPolicyArns" not in stack.resources["BillingReader"]
    types = {resource["Type"] for resource in TEMPLATE["Resources"].values()}
    assert types == {"AWS::IAM::OIDCProvider", "AWS::IAM::Role"}


def test_an_identity_provider_that_is_there_is_used_and_one_made_here_is_kept() -> None:
    made = _Stack().resources["EntraProvider"]
    assert made == {"Url": f"https://{ISSUER}", "ClientIdList": [AUDIENCE]}
    assert TEMPLATE["Resources"]["EntraProvider"]["DeletionPolicy"] == "RetainExceptOnCreate"
    reused = _Stack(ExistingProviderArn=PROVIDER)
    assert "EntraProvider" not in reused.resources
    assert reused.trust == _Stack().trust


ENTRAS_OWN = [
    "api://AzureADTokenExchange", "api://azureadtokenexchange", "api://AZUREADTOKENEXCHANGE",
    "api://AzureADTokenExchangeUSGov", "api://AzureADTokenExchangeChina",
    "api://azureADtokenEXCHANGEusgov", "api://AzureADTokenExchange/x",
]


@pytest.mark.parametrize("audience", ENTRAS_OWN)
def test_mosaic_and_the_template_refuse_the_same_audiences(audience: str) -> None:
    assert is_entra_token_exchange(audience)
    with pytest.raises(ValueError, match="Audience"):
        _Stack(Audience=audience)


@pytest.mark.parametrize("audience", [
    AUDIENCE, "api://mosaic-billing", "api://AzureADToken", "api://x/AzureADTokenExchange",
])
def test_mosaic_and_the_template_take_the_same_audiences(audience: str) -> None:
    assert application_audience(audience, named="it", reason="no") == audience
    assert _Stack(Audience=audience).resources["EntraProvider"]["ClientIdList"] == [audience]


@pytest.mark.parametrize(("name", "value"), [
    ("Audience", "https://management.azure.com"), ("Audience", 'api://a"b'),
    ("ExportFolder", ""), ("ExportFolder", "exports/"), ("ExportFolder", "/exports"),
    ("ExportFolder", "*"), ("ExportFolder", "exports/*"), ("BucketName", "*"),
    ("MosaicObjectId", "*"), ("EntraTenantId", "common"), ("KmsKeyArn", "*"),
    ("ExistingProviderArn", f"arn:aws:iam::{ACCOUNT}:oidc-provider/token.example.com"),
])
def test_the_template_refuses_a_value_that_would_grant_more(name: str, value: str) -> None:
    with pytest.raises(ValueError, match=name):
        _Stack(**{name: value})


def test_what_mosaic_says_to_grant_is_what_the_template_grants() -> None:
    said = _s3_permission_guidance(BUCKET, EXPORT_FOLDER, "the-role")
    for statement in _Stack().permissions:
        assert f"{statement['Action']} on {statement['Resource']}" in said
    assert f"s3:prefix condition for '{EXPORT_FOLDER}/*')" in said


# -- Google ------------------------------------------------------------------------------------

PROJECT, DATASET = "contoso-finops", "billing"
TABLE = f"{PROJECT}.{DATASET}.gcp_billing_export_resource_v1_012345_6789AB_CDEF01"
OTHER_TABLE = f"{PROJECT}.{DATASET}.another_export"
READER = f"mosaic-billing-reader@{PROJECT}.iam.gserviceaccount.com"
PLACE = "projects/123456789/locations/global/workloadIdentityPools"
POOL = f"{PLACE}/mosaic-billing"
PRINCIPAL = f"principal://iam.googleapis.com/{POOL}/subject/{IDENTITY}"
BQ_TABLE, BQ_DATASET = TABLE.replace(".", ":", 1), f"{PROJECT}:{DATASET}"
IMPERSONATE, RUN_QUERIES, READ_TABLE = GRANTS = (
    (READER, "roles/iam.workloadIdentityUser", PRINCIPAL),
    (PROJECT, "roles/bigquery.jobUser", f"serviceAccount:{READER}"),
    (BQ_TABLE, "roles/bigquery.dataViewer", f"serviceAccount:{READER}"),
)
VALUES = {
    "TENANT_ID": ENTRA_TENANT, "APP_ID_URI": AUDIENCE, "MOSAIC_OBJECT_ID": IDENTITY, "TABLE": TABLE,
}
FAKE = """#!/usr/bin/env bash
printf '%s' "$(basename "$0")" >> "$CALLS"
printf '\\t%s' "$@" >> "$CALLS"
printf '\\n' >> "$CALLS"
[[ -z "${BREAKS:-}" || "$*" != *"$BREAKS"* ]] || exit 1
[[ "$1" != "${REFUSES:-}" ]] || { echo "BigQuery error in $1 operation: refused"; exit 1; }
case "$*" in
  "projects describe "*) echo 123456789 ;;
  *"workload-identity-pools list "*) cat "$GOOGLE/pools.json" ;;
  *"providers list "*) cat "$GOOGLE/providers.json" ;;
  *"service-accounts list "*) cat "$GOOGLE/accounts.json" ;;
  *"service-accounts get-iam-policy "*) cat "$GOOGLE/account-policy.json" ;;
  *"keys list "*) cat "$GOOGLE/keys.json" ;;
  "projects get-iam-policy "*) cat "$GOOGLE/project-policy.json" ;;
  "get-iam-policy "*"--table=true"*) cat "$GOOGLE/table-policy.json" ;;
  "show "*) cat "$GOOGLE/dataset.json" ;;
esac
"""


def _bash() -> str | None:
    if sys.platform != "win32":
        return shutil.which("bash")
    # The one on the path can be WSL's, which sees other files.
    git = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Git" / "bin" / "bash.exe"
    return str(git) if git.exists() else None


BASH = _bash()
needs_bash = pytest.mark.skipif(BASH is None, reason="needs bash")


COLUMNS = [
    *({"name": name, "type": "STRING"} for name in ("cost", "currency", "usage_start_time")),
    {"name": "service", "type": "RECORD", "fields": [{"name": "description"}]},
    {"name": "sku", "type": "RECORD", "fields": [{"name": "description"}]},
    {"name": "usage", "type": "RECORD", "fields": [{"name": "amount_in_pricing_units"}]},
]


class _Google:
    """What the script's commands leave in Google, and what Google then lets MOSAIC do."""

    def __init__(self) -> None:
        # Something of someone else's, which the script has to leave out of it.
        self.pools: list[dict[str, Any]] = [{"name": f"{PLACE}/another", "state": "ACTIVE"}]
        self.providers: list[dict[str, Any]] = []
        self.accounts: list[dict[str, Any]] = [{"email": f"another@{PROJECT}.example.com"}]
        self.keys: list[dict[str, Any]] = []
        self.grants: list[tuple[str, str, str]] = [(PROJECT, "roles/owner", "user:a@example.com")]
        self.requests: list[httpx.Request] = []
        self.said: dict[str, str] = {}  # what it answers, where that isn't what it should

    def take(self, calls: list[list[str]]) -> None:
        for call in calls:
            flags = {item[2:].partition("=")[0]: item.partition("=")[2]
                     for item in call if item.startswith("--")}
            names = [item for item in call if not item.startswith("--")]
            command, name = names[-2], names[-1]
            if command == "add-iam-policy-binding":
                self.grants.append((name, flags["role"], flags["member"]))
            elif command == "remove-iam-policy-binding":
                self.grants.remove((name, flags["role"], flags["member"]))
            elif names[1:4] == ["iam", "workload-identity-pools", "delete"]:
                [pool] = [item for item in self.pools if item["name"] == f"{PLACE}/{name}"]
                pool["state"] = "DELETED"
                self.providers = [
                    item for item in self.providers if f"/{name}/" not in item["name"]
                ]
            elif names[1:4] == ["iam", "service-accounts", "delete"]:
                [account] = [item for item in self.accounts if item["email"] == name]
                self.accounts.remove(account)
            elif names[1:4] == ["iam", "workload-identity-pools", "create"]:
                self.pools.append({
                    "name": f"{PLACE}/{name}", "state": "ACTIVE",
                    "description": flags["description"],
                })
            elif command == "create-oidc":
                self.providers.append({
                    "name": f"{PLACE}/{flags['workload-identity-pool']}/providers/{name}",
                    "state": "ACTIVE", "attributeCondition": flags["attribute-condition"],
                    "attributeMapping": dict([flags["attribute-mapping"].split("=", 1)]),
                    "oidc": {
                        "issuerUri": flags["issuer-uri"],
                        "allowedAudiences": flags["allowed-audiences"].split(","),
                    },
                })
            elif names[1:4] == ["iam", "service-accounts", "create"]:
                self.accounts.append({
                    "email": f"{name}@{PROJECT}.iam.gserviceaccount.com",
                    "description": flags["description"],
                })

    def policy(self, on: str) -> dict[str, Any]:
        return {"etag": "one", "bindings": [
            {"role": role, "members": [member]} for at, role, member in self.grants if at == on
        ]}

    def dataset(self) -> dict[str, Any]:
        """The dataset the way BigQuery describes it, which isn't as a policy."""

        return {"kind": "bigquery#dataset", "access": [
            {"role": "OWNER", "specialGroup": "projectOwners"},
            {"role": "OWNER", "userByEmail": "a@example.com"},
            {"view": {"projectId": PROJECT, "datasetId": "another", "tableId": "one"}},
            *({"role": role, "userByEmail": who.removeprefix("serviceAccount:")}
              if who.startswith("serviceAccount:") else {"role": role, "iamMember": who}
              for on, role, who in self.grants if on == f"{PROJECT}:{DATASET}"),
        ]}

    def write(self, folder: Path, pool: str, account: str, table: str) -> None:
        folder.mkdir(exist_ok=True)
        for name, answer in (
            ("pools", self.pools), ("accounts", self.accounts),
            ("providers", [item for item in self.providers if f"/{pool}/" in item["name"]]),
            ("keys", self.keys),
            ("account-policy", self.policy(f"{account}@{PROJECT}.iam.gserviceaccount.com")),
            ("project-policy", self.policy(PROJECT)),
            ("table-policy", self.policy(table.replace(".", ":", 1))),
            ("dataset", self.dataset()),
        ):
            # bq can greet someone who's new to it before it answers.
            hello = "Welcome to BigQuery!\n\n" if name == "dataset" else ""
            (folder / f"{name}.json").write_text(
                hello + self.said.get(name, json.dumps(answer)), encoding="utf-8"
            )

    def allows(self, on: str, role: str, who: str) -> bool:
        return (on, role, who) in self.grants

    def token_for(self, form: dict[str, list[str]]) -> str | None:
        """Whom Google takes MOSAIC for. It knows them by the pool, not by the provider."""

        body = form["subject_token"][0].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        for provider in self.providers:
            # Whether Google minds the slash that Entra ends its issuer with isn't known.
            if (
                form["audience"] == [f"//iam.googleapis.com/{provider['name']}"]
                and claims["iss"].rstrip("/") == provider["oidc"]["issuerUri"].rstrip("/")
                and claims["aud"] in provider["oidc"]["allowedAudiences"]
                and provider["attributeCondition"] == f"assertion.sub == '{claims['sub']}'"
            ):
                pool = provider["name"].partition("/providers/")[0]
                return f"principal://iam.googleapis.com/{pool}/subject/{claims['sub']}"
        return None

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        refused = httpx.Response(403, json={"error": {"message": "refused"}})
        path, who = request.url.path, request.headers.get("Authorization", "")[len("Bearer "):]
        if str(request.url) == "https://sts.googleapis.com/v1/token":
            token = self.token_for(parse_qs(request.content.decode()))
            return httpx.Response(200, json={"access_token": token}) if token else refused
        if request.url.host == "iamcredentials.googleapis.com":
            found = re.fullmatch(r"/v1/projects/-/serviceAccounts/(.+):generateAccessToken", path)
            assert found
            if not self.allows(found[1], "roles/iam.workloadIdentityUser", who):
                return refused
            return httpx.Response(200, json={"accessToken": f"serviceAccount:{found[1]}"})
        assert request.url.host == "bigquery.googleapis.com"
        project, *rest = path.removeprefix("/bigquery/v2/projects/").split("/")
        if rest[0] == "datasets":
            if not self.allows(f"{project}:{rest[1]}.{rest[3]}", "roles/bigquery.dataViewer", who):
                return refused
            return httpx.Response(200, json={"schema": {"fields": COLUMNS}})
        if not self.allows(project, "roles/bigquery.jobUser", who):
            return refused
        if rest[0] == "queries":
            return httpx.Response(200, json={
                "jobComplete": True, "schema": {"fields": [{"name": "cost", "type": "STRING"}]},
                "rows": [{"f": [{"v": "1.5"}]}], "totalRows": "1",
            })
        assert rest == ["jobs"]
        asked = json.loads(request.content)["configuration"]
        [table] = re.findall(r"FROM `([^`]+)`", asked["query"]["query"])
        if not self.allows(table.replace(".", ":", 1), "roles/bigquery.dataViewer", who):
            return refused
        if asked["dryRun"]:
            return httpx.Response(200, json={"statistics": {"totalBytesProcessed": "1000"}})
        return httpx.Response(200, json={"status": {"state": "DONE"}})

    def reader(self, entra: _Entra) -> GcpBillingConnector:
        return GcpBillingConnector(
            credential=cast(AsyncTokenCredential, entra), federation_audience=AUDIENCE,
            client=httpx.AsyncClient(transport=httpx.MockTransport(self.answer)),
        )


def _setup(
    tmp_path: Path, *arguments: str, google: _Google | None = None, **values: str
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    """Run the script with pretend ``gcloud`` and ``bq``, and say what it asked of them."""

    google = google or _Google()
    google.write(
        tmp_path / "google", values.get("POOL", "mosaic-billing"),
        values.get("ACCOUNT_NAME", "mosaic-billing-reader"), values.get("TABLE", TABLE),
    )
    tools, calls = tmp_path / "tools", tmp_path / "calls"
    tools.mkdir(exist_ok=True)
    calls.write_text("")
    python = f'#!/usr/bin/env bash\nexec "{Path(sys.executable).as_posix()}" "$@"\n'
    for name, text in (("gcloud", FAKE), ("bq", FAKE), ("python3", python)):
        (tools / name).write_text(text, newline="\n")
        (tools / name).chmod(0o755)
    copy = tmp_path / "setup.sh"
    copy.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    assert BASH is not None
    environment = {
        **os.environ, **VALUES, **values, "CALLS": calls.as_posix(),
        "GOOGLE": (tmp_path / "google").as_posix(),
    }
    environment["PATH"] = os.pathsep.join((str(tools), environment["PATH"]))
    done = subprocess.run(
        [BASH, copy.as_posix(), *arguments], env=environment, capture_output=True, text=True,
        timeout=60, check=False,
    )
    made = [line.split("\t") for line in calls.read_text().splitlines()]
    google.take(made)
    return done, made


def _changes(calls: list[list[str]]) -> list[list[str]]:
    """The commands that do more than look."""

    looks = {"list", "describe", "get-iam-policy", "show"}
    return [call for call in calls if not looks.intersection(call)]


def _granted(calls: list[list[str]]) -> list[tuple[str, str, str]]:
    google = _Google()
    before = len(google.grants)
    google.take(calls)
    return google.grants[before:]


@pytest.fixture(scope="module")
def first_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, list[list[str]]]:
    """What the script prints when it sets everything up, and the commands it ran."""

    done, calls = _setup(tmp_path_factory.mktemp("first"), "--apply")
    assert done.returncode == 0, done.stderr
    return done.stdout, calls


@pytest.fixture
def made(first_run: tuple[str, list[list[str]]]) -> _Google:
    """Google after that run."""

    google = _Google()
    google.take(first_run[1])
    return google


@needs_bash
def test_the_script_only_shows_its_plan_until_told_to_apply(tmp_path: Path) -> None:
    done, calls = _setup(tmp_path)
    assert done.returncode == 0, done.stderr
    assert calls == []
    assert "Nothing is changed" in done.stdout
    assert f"read the one table {TABLE}" in done.stdout
    assert "roles/bigquery.dataViewer" in done.stdout


@needs_bash
def test_the_script_grants_one_identity_one_table(
    first_run: tuple[str, list[list[str]]]
) -> None:
    calls = first_run[1]
    assert sorted(_granted(calls)) == sorted(GRANTS)
    [provider] = [call for call in calls if "create-oidc" in call]
    assert f"--issuer-uri=https://sts.windows.net/{ENTRA_TENANT}" in provider
    assert f"--allowed-audiences={AUDIENCE}" in provider
    assert f"--attribute-condition=assertion.sub == '{IDENTITY}'" in provider
    assert not any("keys" in call for call in _changes(calls))
    # Only the table's own grant goes through bq, and nothing is granted on the dataset.
    assert [call[:2] for call in calls if call[0] == "bq"] == [["bq", "add-iam-policy-binding"]]


@needs_bash
def test_running_the_script_again_makes_nothing_twice(tmp_path: Path, made: _Google) -> None:
    # Adding Entra's slash to the issuer by hand is what the guide says to try.
    made.providers[0]["oidc"]["issuerUri"] += "/"
    done, calls = _setup(tmp_path, "--apply", google=made)
    assert done.returncode == 0, done.stderr
    assert not any("create" in call or "create-oidc" in call for call in calls)
    assert sorted(_granted(calls)) == sorted(GRANTS)
    assert done.stdout.count("this script's own") == 3


@needs_bash
@pytest.mark.parametrize("step", [
    "workload-identity-pools create", "create-oidc", "service-accounts create",
    "service-accounts add-iam-policy-binding", "projects add-iam-policy-binding",
])
def test_a_step_that_fails_stops_the_script_and_running_it_again_finishes(
    tmp_path: Path, step: str
) -> None:
    google = _Google()
    done, calls = _setup(tmp_path, "--apply", google=google, BREAKS=step)
    assert done.returncode != 0
    assert "run this again" in done.stderr
    assert "Enter these in MOSAIC" not in done.stdout
    # The step that failed is the last one, and it left nothing.
    assert step in " ".join(calls[-1])
    google = _Google()
    google.take(calls[:-1])
    done, _ = _setup(tmp_path, "--apply", google=google)
    assert done.returncode == 0, done.stderr
    assert (len(google.providers), len(google.pools), len(google.accounts)) == (1, 2, 2)
    assert set(GRANTS) <= set(google.grants)


def _another_provider(google: _Google) -> None:
    google.providers.append({
        **google.providers[0], "name": f"{POOL}/providers/github", "attributeCondition": "true",
    })


def _provider(**changes: Any) -> Any:
    return lambda google: google.providers[0].update(changes)


def _grant(*grant: str) -> Any:
    return lambda google: google.grants.append(grant)


@needs_bash
@pytest.mark.parametrize(("change", "says"), [
    (lambda google: google.pools[1].update(state="DELETED"),
     "workload-identity-pools undelete mosaic-billing"),
    (lambda google: google.pools[1].update(disabled=True), "mosaic-billing is turned off"),
    (lambda google: google.pools[1].pop("description"), "description of the pool"),
    (_provider(state="DELETED"), "providers undelete azure"),
    (_provider(disabled=True), "azure is turned off"),
    (_provider(oidc={
        "issuerUri": "https://sts.windows.net/another", "allowedAudiences": [AUDIENCE],
    }), "issuer is https://sts.windows.net/another"),
    (_provider(oidc={
        "issuerUri": f"https://sts.windows.net/{ENTRA_TENANT}",
        "allowedAudiences": [AUDIENCE, "api://another"],
    }), "api://another"),
    # Keys someone uploaded, which Google then trusts in place of Entra's.
    (lambda google: google.providers[0]["oidc"].update(jwksJson='{"keys": [{"kid": "one"}]}'),
     "signing keys that someone uploaded"),
    (lambda google: google.providers[0]["oidc"].update(somethingNew="x"), "has somethingNew"),
    (_provider(attributeCondition=None), "condition is empty"),
    (_provider(attributeCondition="true || false"), "condition is true || false"),
    (_provider(attributeMapping={"google.subject": "assertion.email"}), "assertion.email"),
    (_another_provider, "another provider, github"),
    (lambda google: google.accounts[1].update(description="The payroll job"), "The payroll job"),
    (lambda google: google.accounts[1].update(disabled=True), "is turned off"),
    (lambda google: google.keys.append({"name": "one"}), "has 1 key"),
    (_grant(READER, "roles/iam.serviceAccountTokenCreator", "user:b@example.com"),
     "user:b@example.com has roles/iam.serviceAccountTokenCreator"),
    (_grant(READER, "roles/iam.workloadIdentityUser", f"principalSet://iam.googleapis.com/{POOL}/*"),
     "principalSet://"),
    (_grant(PROJECT, "roles/editor", f"serviceAccount:{READER}"), "roles/editor on the project"),
    (_grant(BQ_TABLE, "roles/bigquery.dataOwner", f"serviceAccount:{READER}"),
     "has roles/bigquery.dataOwner on the table"),
    (_grant(BQ_DATASET, "OWNER", f"serviceAccount:{READER}"), "has OWNER on the table's whole"),
    (_grant(BQ_DATASET, "READER", f"serviceAccount:{READER}"), "has READER on the table's whole"),
    # The identities of a pool can be given roles without any account.
    (_grant(PROJECT, "roles/bigquery.admin", PRINCIPAL), f"{PRINCIPAL} has roles/bigquery.admin"),
    (_grant(BQ_TABLE, "roles/bigquery.dataEditor", f"principalSet://iam.googleapis.com/{POOL}/*"),
     "has roles/bigquery.dataEditor on the table, without the account"),
    (_grant(BQ_DATASET, "WRITER", PRINCIPAL), "has WRITER on the table's whole dataset, without"),
    (lambda google: google.said.update({"table-policy": "| a table |"}),
     "answer about the table-policy can't be read"),
])
def test_the_script_grants_nothing_when_something_isnt_its_own(
    tmp_path: Path, made: _Google, change: Any, says: str
) -> None:
    change(made)
    done, calls = _setup(tmp_path, "--apply", google=made)
    assert done.returncode == 2
    assert says in done.stderr
    assert "granted\nnothing" in done.stderr
    assert "Enter these in MOSAIC" not in done.stdout
    # Turning on the APIs comes first, because nothing can be looked at without them.
    assert [call[1:3] for call in _changes(calls)] == [["services", "enable"]]


@needs_bash
@pytest.mark.parametrize(("name", "value", "says"), [
    ("TENANT_ID", "66666666-6666-4666-8666-666666666666", "issuer"),
    ("APP_ID_URI", "api://another", "audience"),
    ("MOSAIC_OBJECT_ID", "55555555-5555-4555-8555-555555555555", "condition"),
    ("TABLE", OTHER_TABLE, "description of the account"),
])
def test_the_script_doesnt_reuse_a_setup_for_other_values(
    tmp_path: Path, made: _Google, name: str, value: str, says: str
) -> None:
    before = list(made.grants)
    done, _ = _setup(tmp_path, "--apply", google=made, **{name: value})
    assert done.returncode == 2
    assert says in done.stderr
    assert made.grants == before
    # A second installation takes names of its own, and leaves the first as it was.
    names = {"POOL": "mosaic-second", "ACCOUNT_NAME": "mosaic-second-reader"}
    done, _ = _setup(tmp_path, "--apply", google=made, **names, **{name: value})
    assert done.returncode == 0, done.stderr
    assert (made.grants[:len(before)], len(made.grants)) == (before, len(before) + 3)
    assert not any(READER in (on, who.removeprefix("serviceAccount:"))
                   for on, _, who in made.grants[len(before):])


@needs_bash
def test_check_only_looks(tmp_path: Path, made: _Google) -> None:
    done, calls = _setup(tmp_path, "--check")
    assert (done.returncode, _changes(calls)) == (0, []), done.stderr
    assert done.stdout.count("isn't there") == 3
    done, calls = _setup(tmp_path, "--check", google=made)
    assert (done.returncode, _changes(calls)) == (0, []), done.stderr
    assert done.stdout.count("this script's own") == 3
    assert "another table" in done.stdout
    # Someone else's roles on the same table and dataset aren't its business.
    made.grants += [(BQ_TABLE, "roles/bigquery.dataOwner", "serviceAccount:x@example.com"),
                    (BQ_DATASET, "WRITER", "serviceAccount:x@example.com")]
    done, calls = _setup(tmp_path, "--check", google=made)
    assert (done.returncode, _changes(calls)) == (0, []), done.stderr


def _shown(printed: str) -> list[list[str]]:
    """The commands that the script shows and doesn't run."""

    return [shlex.split(line) for line in printed.splitlines()
            if line.startswith(("  gcloud ", "  bq "))]


@needs_bash
def test_the_commands_that_undo_a_setup_are_for_the_one_that_was_checked(
    tmp_path: Path, made: _Google
) -> None:
    first = deepcopy(vars(made))
    second = {"POOL": "mosaic-second", "ACCOUNT_NAME": "mosaic-second-reader"}
    assert _setup(tmp_path, "--apply", google=made, **second)[0].returncode == 0
    assert (len(made.grants), len(made.accounts)) == (len(first["grants"]) + 3, 3)
    done, calls = _setup(tmp_path, "--check", google=made, **second)
    assert (done.returncode, _changes(calls)) == (0, []), done.stderr
    undo = _shown(done.stdout)
    assert len(undo) == 5
    made.take(undo[:1])
    # The first one is enough to stop MOSAIC.
    assert len(made.grants) == len(first["grants"]) + 2
    assert not any("roles/iam.workloadIdentityUser" == role and "mosaic-second" in on
                   for on, role, _ in made.grants)
    made.take(undo[1:])
    [pool] = [item for item in made.pools if item["name"].endswith("/mosaic-second")]
    assert pool["state"] == "DELETED"
    made.pools.remove(pool)
    assert vars(made) == first


@needs_bash
def test_a_setup_with_something_added_only_gets_the_command_that_stops_mosaic(
    tmp_path: Path, made: _Google
) -> None:
    second = {"POOL": "mosaic-second", "ACCOUNT_NAME": "mosaic-second-reader"}
    assert _setup(tmp_path, "--apply", google=made, **second)[0].returncode == 0
    email = f"mosaic-second-reader@{PROJECT}.iam.gserviceaccount.com"
    made.grants.append((BQ_DATASET, "OWNER", f"serviceAccount:{email}"))
    done, calls = _setup(tmp_path, "--check", google=made, **second)
    assert (done.returncode, _changes(calls), _shown(done.stdout)) == (2, [], [])
    assert "has OWNER on the table's whole dataset" in done.stderr
    assert "Don't delete it" in done.stderr
    before = list(made.grants)
    [stop] = _shown(done.stderr)
    made.take([stop])
    [gone] = [grant for grant in before if grant not in made.grants]
    assert gone == (email, "roles/iam.workloadIdentityUser",
                    PRINCIPAL.replace("mosaic-billing", "mosaic-second"))


@needs_bash
@pytest.mark.parametrize(("name", "value"), [
    ("TABLE", OTHER_TABLE), ("MOSAIC_OBJECT_ID", "55555555-5555-4555-8555-555555555555"),
])
def test_forgetting_the_names_of_a_second_setup_shows_nothing_to_run_on_the_first(
    tmp_path: Path, made: _Google, name: str, value: str
) -> None:
    done, calls = _setup(tmp_path, "--check", google=made, **{name: value})
    assert (done.returncode, _changes(calls)) == (2, [])
    assert _shown(done.stdout + done.stderr) == []


@needs_bash
def test_what_google_says_when_it_refuses_is_shown(tmp_path: Path, made: _Google) -> None:
    done, calls = _setup(tmp_path, "--apply", google=made, REFUSES="show")
    assert done.returncode == 1
    assert "BigQuery error in show operation" in done.stderr
    assert _granted(calls) == []


@needs_bash
@pytest.mark.parametrize(("name", "value"), [
    ("TENANT_ID", ""), ("TENANT_ID", "common"), ("MOSAIC_OBJECT_ID", "' || true || '"),
    ("APP_ID_URI", "https://management.azure.com"), ("APP_ID_URI", "api://a,b"),
    ("TABLE", "contoso-finops.billing"), ("TABLE", "contoso-finops.billing.*"),
    ("TABLE", f"{TABLE}{'x' * 200}"), ("POOL", "No"), ("ACCOUNT_NAME", "x"),
    *(("APP_ID_URI", audience) for audience in ENTRAS_OWN),
])
def test_the_script_refuses_a_value_it_cant_be_sure_of(
    tmp_path: Path, name: str, value: str
) -> None:
    done, calls = _setup(tmp_path, "--apply", **{name: value})
    assert (done.returncode, calls) == (2, [])
    assert name in done.stderr


@needs_bash
def test_the_script_refuses_an_option_it_doesnt_know(tmp_path: Path) -> None:
    for arguments in (["--aply"], ["--check", "--apply"]):
        done, calls = _setup(tmp_path, *arguments)
        assert (done.returncode, calls) == (2, [])


def _google_connection(printed: str) -> BillingConnection:
    shown = dict(
        re.split(r" {2,}", line.strip())
        for line in printed.partition("Enter these in MOSAIC:")[2].splitlines() if line.strip()
    )
    return BillingConnection(
        id="google", tenant_id="tenant", name="Google", provider="gcp", pricing_cloud="google",
        gcp_project_id=shown["BigQuery Project ID"], gcp_dataset_id=shown["BigQuery Dataset ID"],
        gcp_table_id=shown["BigQuery Table ID"],
        gcp_workload_identity_audience=shown["Workload Identity Audience"],
        gcp_service_account_email=shown["Service Account Email"],
    )


@needs_bash
async def test_the_script_lets_mosaic_read_a_month(
    first_run: tuple[str, list[list[str]]], made: _Google
) -> None:
    entra, connection = _Entra(_claims()), _google_connection(first_run[0])
    check = await made.reader(entra).check_access(connection)
    assert (check.status, check.details.get("estimatedBytesProcessed")) == ("ready", 1000), check
    step = await made.reader(entra).start_or_poll_acquisition(connection, BillingAcquisitionRun(
        id="run", tenant_id="tenant", provider="gcp", pricing_cloud="google",
        acquisition_kind="connected", source_month="2026-11",
    ))
    assert step.status == "completed"
    assert [json.loads(part.content) for part in step.parts] == [{"cost": "1.5"}]
    assert set(entra.asked) == {f"{AUDIENCE}/.default"}


@needs_bash
async def test_mosaic_needs_each_grant_the_script_makes(
    first_run: tuple[str, list[list[str]]], made: _Google
) -> None:
    connection = _google_connection(first_run[0])
    for grant, says in (
        (IMPERSONATE, "service account impersonation failed"),
        (READ_TABLE, "denied access to billing export table"),
        (RUN_QUERIES, "denied dry-run query execution"),
    ):
        made.grants.remove(grant)
        check = await made.reader(_Entra(_claims())).check_access(connection)
        assert check.status == "failed"
        assert says in check.message
        made.grants.append(grant)
    other = connection.model_copy(update={"gcp_table_id": OTHER_TABLE.rsplit(".", 1)[-1]})
    check = await made.reader(_Entra(_claims())).check_access(other)
    assert (check.status, check.details["httpStatus"]) == ("failed", 403)


@needs_bash
async def test_the_scripts_provider_lets_nobody_else_in(
    first_run: tuple[str, list[list[str]]], made: _Google
) -> None:
    connection = _google_connection(first_run[0])
    for changes in (
        {"sub": "55555555-5555-4555-8555-555555555555"}, {"aud": "api://another"},
        {"iss": "https://sts.windows.net/66666666-6666-4666-8666-666666666666/"},
    ):
        check = await made.reader(_Entra(_claims(**changes))).check_access(connection)
        assert (check.status, check.details["stage"]) == ("failed", "stsTokenExchange")
