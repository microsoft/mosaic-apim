"""Sign MOSAIC in to one AWS IAM role with its own Azure identity, storing no AWS secret.

MOSAIC asks Microsoft Entra for a token of its own identity and exchanges it at AWS STS
(``AssumeRoleWithWebIdentity``) for a temporary session of the role. The AWS billing connector does
the same with a different role.

The token and the session are secrets. They live in the caller's memory for the length of one
renewal. No error here repeats either, or anything AWS answered apart from its error code.
"""

import re
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from azure.core.credentials_async import AsyncTokenCredential
from azure.core.exceptions import AzureError

from mosaic_api.bedrock_key_lifecycle import KEY_LIFETIME, KeyFailureStep
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.billing_aws import AwsSessionCredentials
from mosaic_api.integrations.entra_audiences import (
    AWS_TOKEN_VERSION_REMEDY,
    application_audience,
    aws_token_claims,
)
from mosaic_api.integrations.mcp.credentials import scope_for_audience

STS_API_VERSION = "2011-06-15"
AWS_AUDIENCE_SETTING = "MOSAIC_AWS_FEDERATION_AUDIENCE"
# The page shows the policies only while someone is turning renewal on. Turning it off to see them
# would also end the reading of AWS's model list, so this never asks for that.
_UPDATE_AWS = (
    "Then give the AWS role the new audience. If renewal is off, turning it on shows the policies "
    "to paste. If it's on, leave it on: MOSAIC's upgrade guide says how to get the same policies."
)
_ROLE_ARN = re.compile(
    r"^arn:(?P<partition>aws|aws-us-gov):iam::(?P<account>\d{12}):role/"
    r"(?P<name>[\w+=,.@/-]{1,512})$",
    re.ASCII,
)
_ERROR_CODE = re.compile(r"^[A-Za-z][A-Za-z0-9.]{0,63}$")


class KeyStepError(Exception):
    """A renewal step that failed, said without a secret. ``code`` is an error code or status."""

    def __init__(
        self, step: KeyFailureStep, message: str, *, code: str | None = None,
        remedy: str | None = None, certain: bool = True,
    ) -> None:
        super().__init__(message)
        self.step = step
        self.message = message
        self.code = code
        self.remedy = remedy
        # Whether MOSAIC knows that the step changed nothing.
        self.certain = certain


@dataclass(frozen=True)
class AwsRole:
    arn: str
    partition: str
    account: str
    name: str

    @classmethod
    def parse(cls, value: str, *, region: str) -> "AwsRole":
        match = _ROLE_ARN.fullmatch(value.strip())
        if match is None:
            raise ValueError(
                "Expected an AWS role such as arn:aws:iam::111122223333:role/mosaic-bedrock-keys"
            )
        expected = "aws-us-gov" if region.startswith("us-gov-") else "aws"
        if match["partition"] != expected:
            raise ValueError(
                f"A role for {region} starts with arn:{expected}:iam. AWS GovCloud (US) and "
                "commercial AWS have separate accounts and roles"
            )
        return cls(value.strip(), match["partition"], match["account"], match["name"])


@dataclass(frozen=True)
class AwsRoleSession:
    credentials: AwsSessionCredentials = field(repr=False)
    ends_at: datetime


@dataclass(frozen=True)
class MosaicIdentity:
    """Who AWS sees when MOSAIC signs in, which is what a role's trust policy has to name."""

    issuer: str
    audience: str
    subject: str


# What an AWS answer means for the person who set the role up. Read 22 December 2026 from the
# AssumeRoleWithWebIdentity reference and the common STS errors.
_REMEDIES = {
    "AccessDenied": (
        "Check that the role exists, and that its trust policy names MOSAIC's identity and "
        "audience."
    ),
    "InvalidIdentityToken": (
        "Check that the AWS account has an identity provider for MOSAIC's Microsoft Entra tenant, "
        "with MOSAIC's audience."
    ),
    "IDPCommunicationError": "AWS couldn't reach Microsoft Entra to check MOSAIC's token.",
    "RegionDisabledException": "Turn on AWS STS for this region in the AWS account.",
    "ValidationError": (
        "Set the role's maximum session duration to 12 hours, and check the role's ARN."
    ),
}


class AwsRoleSignIn:
    def __init__(
        self,
        credential: AsyncTokenCredential,
        *,
        audience: str,
        client: httpx.AsyncClient | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._credential = credential
        self._audience = audience
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0), follow_redirects=False
        )
        self._owns_client = client is None

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _checked_audience(self) -> str:
        """The deployment's audience, checked each time it's used. A bad one stops only this."""

        audience = self._audience.strip()
        if not audience:
            raise KeyStepError(
                KeyFailureStep.SIGN_IN,
                f"MOSAIC can't sign in to AWS until {AWS_AUDIENCE_SETTING} is set.",
                code="AudienceNotSet",
                remedy=(
                    "Set it to the application ID URI of an app registration, such as "
                    f"api://<application ID>. {_UPDATE_AWS}"
                ),
            )
        try:
            return application_audience(
                audience, named=AWS_AUDIENCE_SETTING, reason="awsAudienceInvalid"
            )
        except ValidationError as error:
            raise KeyStepError(
                KeyFailureStep.SIGN_IN,
                f"MOSAIC can't sign in to AWS with the audience in {AWS_AUDIENCE_SETTING}.",
                code="AudienceRefused",
                remedy=f"{error.message} {_UPDATE_AWS}",
            ) from None

    async def _token(self) -> tuple[str, dict[str, Any]]:
        """MOSAIC's own token and what it says, checked before AWS or an administrator sees it."""

        audience = self._checked_audience()
        try:
            token = (await self._credential.get_token(scope_for_audience(audience))).token
        except AzureError as error:
            raise KeyStepError(
                KeyFailureStep.SIGN_IN,
                "MOSAIC couldn't get a Microsoft Entra token for its own identity.",
                code=type(error).__name__,
                remedy=(
                    "Check that MOSAIC runs with its managed identity, and that the audience in "
                    f"{AWS_AUDIENCE_SETTING} exists in the tenant."
                ),
            ) from None
        try:
            return token, aws_token_claims(token)
        except ValidationError as error:
            version = error.details["reason"] == "entraTokenVersion"
            raise KeyStepError(
                KeyFailureStep.SIGN_IN,
                error.message,
                code="TokenVersion2" if version else "TokenUnreadable",
                remedy=f"{AWS_TOKEN_VERSION_REMEDY} {_UPDATE_AWS}" if version else None,
            ) from None

    async def identity(self) -> MosaicIdentity:
        """The issuer, audience and subject of MOSAIC's token. None of them is a secret."""

        _, claims = await self._token()
        try:
            return MosaicIdentity(str(claims["iss"]), str(claims["aud"]), str(claims["sub"]))
        except KeyError:
            raise KeyStepError(
                KeyFailureStep.SIGN_IN, "MOSAIC couldn't read its own Microsoft Entra token.",
                code="TokenUnreadable",
            ) from None

    async def session(
        self,
        role: AwsRole,
        *,
        region: str,
        name: str,
        allow: Callable[[], Awaitable[None]] | None = None,
    ) -> AwsRoleSession:
        """A 12-hour session of the role, the longest AWS gives and the longest a key can last.

        ``allow`` is awaited once Microsoft Entra has answered, immediately before the request to
        AWS, and raises to stop it.
        """

        token, _ = await self._token()
        if allow is not None:
            await allow()
        try:
            response = await self._client.post(
                f"https://sts.{region}.amazonaws.com/",
                data={
                    "Action": "AssumeRoleWithWebIdentity",
                    "Version": STS_API_VERSION,
                    "RoleArn": role.arn,
                    "RoleSessionName": name,
                    "WebIdentityToken": token,
                    "DurationSeconds": str(int(KEY_LIFETIME.total_seconds())),
                },
                headers={"Accept": "application/xml"},
                follow_redirects=False,
            )
        except httpx.HTTPError as error:
            raise KeyStepError(
                KeyFailureStep.SIGN_IN,
                "MOSAIC couldn't reach AWS to sign in to the role.",
                code=type(error).__name__,
            ) from None
        if not 200 <= response.status_code < 300:
            code = _error_code(response.text) or f"HTTP {response.status_code}"
            raise KeyStepError(
                KeyFailureStep.SIGN_IN,
                f"AWS refused MOSAIC's sign-in to role {role.name}.",
                code=code,
                remedy=_REMEDIES.get(code),
            )
        return _session(response.text, role)


def _tree(body: str) -> ET.Element | None:
    # STS never sends a document type, and expanding one is how XML is used to exhaust memory.
    if "<!" in body:
        return None
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return None
    for element in root.iter():
        element.tag = element.tag.rpartition("}")[2]
    return root


def _error_code(body: str) -> str | None:
    root = _tree(body)
    code = (root.findtext(".//Error/Code") or "").strip() if root is not None else ""
    return code if _ERROR_CODE.fullmatch(code) else None


def _session(body: str, role: AwsRole) -> AwsRoleSession:
    root = _tree(body)
    values = {
        name: (root.findtext(f".//Credentials/{name}") or "").strip() if root is not None else ""
        for name in ("AccessKeyId", "SecretAccessKey", "SessionToken", "Expiration")
    }
    try:
        ends_at = datetime.fromisoformat(values["Expiration"])
    except ValueError:
        ends_at = None
    if ends_at is None or ends_at.tzinfo is None or not all(values.values()):
        raise KeyStepError(
            KeyFailureStep.SIGN_IN, "AWS answered MOSAIC's sign-in without a complete session."
        )
    return AwsRoleSession(
        AwsSessionCredentials(
            access_key_id=values["AccessKeyId"],
            secret_access_key=values["SecretAccessKey"],
            session_token=values["SessionToken"],
            assumed_role_arn=role.arn,
        ),
        ends_at.astimezone(UTC),
    )
