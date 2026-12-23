"""Make a short-term Amazon Bedrock API key, and read the dates inside one.

AWS has no call that issues a short-term key. A key is a request to one fixed action,
``CallWithBearerToken``, signed in advance with AWS credentials and encoded. This follows AWS's own
open-source generators (aws-bedrock-token-generator-python and -js, read 22 December 2026), because
the AWS user guide doesn't describe the format.

A key is a secret. Nothing here logs one, and no error repeats one.
"""

import base64
import binascii
import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, quote

from pydantic import SecretStr

from mosaic_api.bedrock_key_lifecycle import KEY_LIFETIME
from mosaic_api.integrations.billing_aws import AwsSessionCredentials, derive_sigv4_signing_key

KEY_PREFIX = "bedrock-api-key-"
_HOST = "bedrock.amazonaws.com"
_SERVICE = "bedrock"
_ACTION = "CallWithBearerToken"
_ALGORITHM = "AWS4-HMAC-SHA256"
_VERSION_SUFFIX = "&Version=1"
_EMPTY_BODY_HASH = hashlib.sha256(b"").hexdigest()
_AMZ_DATE = "%Y%m%dT%H%M%SZ"


def _encoded(pairs: list[tuple[str, str]]) -> str:
    return "&".join(f"{quote(name, safe='-_.~')}={quote(value, safe='-_.~')}"
                    for name, value in pairs)


def presigned_query(
    *,
    method: str,
    host: str,
    path: str,
    operation: list[tuple[str, str]],
    credentials: AwsSessionCredentials,
    region: str,
    service: str,
    now: datetime,
    expires: timedelta,
    payload_hash: str = _EMPTY_BODY_HASH,
) -> str:
    """The signed query string of an AWS Signature Version 4 request, signing only its host."""

    stamp = now.astimezone(UTC).strftime(_AMZ_DATE)
    scope = f"{stamp[:8]}/{region}/{service}/aws4_request"
    pairs = [
        *operation,
        ("X-Amz-Algorithm", _ALGORITHM),
        ("X-Amz-Credential", f"{credentials.access_key_id}/{scope}"),
        ("X-Amz-Date", stamp),
        ("X-Amz-Expires", str(int(expires.total_seconds()))),
        ("X-Amz-SignedHeaders", "host"),
    ]
    if credentials.session_token:
        pairs.append(("X-Amz-Security-Token", credentials.session_token))
    query = _encoded(pairs)
    canonical = "\n".join(
        (method, path, "&".join(sorted(query.split("&"))), f"host:{host}\n", "host", payload_hash)
    )
    to_sign = "\n".join(
        (_ALGORITHM, stamp, scope, hashlib.sha256(canonical.encode()).hexdigest())
    )
    signing_key = derive_sigv4_signing_key(
        credentials.secret_access_key, stamp[:8], region, service=service
    )
    signature = hmac.new(signing_key, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"{query}&X-Amz-Signature={signature}"


def make_short_term_key(
    credentials: AwsSessionCredentials, *, region: str, now: datetime, session_ends: datetime
) -> tuple[SecretStr, datetime]:
    """A key for one region, and when it stops working: 12 hours, or when the session ends."""

    # Whole seconds, because that's all the signed request carries.
    now = now.astimezone(UTC).replace(microsecond=0)
    lifetime = min(KEY_LIFETIME, session_ends - now)
    lifetime = timedelta(seconds=int(lifetime.total_seconds()))
    if lifetime <= timedelta(0):
        raise ValueError("The AWS session has already ended")
    query = presigned_query(
        method="POST",
        host=_HOST,
        path="/",
        operation=[("Action", _ACTION)],
        credentials=credentials,
        region=region,
        service=_SERVICE,
        now=now,
        expires=lifetime,
    )
    request = f"{_HOST}/?{query}{_VERSION_SUFFIX}"
    key = KEY_PREFIX + base64.b64encode(request.encode()).decode()
    return SecretStr(key), now + lifetime


@dataclass(frozen=True)
class KeyDates:
    made_at: datetime
    expires_at: datetime


def read_key_dates(key: str) -> KeyDates | None:
    """When a short-term key was made and ends, from the key itself.

    None for anything else. An AWS long-term key carries no dates, so MOSAIC can't know its expiry.
    """

    if not key.startswith(KEY_PREFIX):
        return None
    encoded = key.removeprefix(KEY_PREFIX)
    try:
        request = base64.b64decode(encoded, validate=True).decode("ascii")
        fields = dict(parse_qsl(request.partition("?")[2]))
        made_at = datetime.strptime(fields["X-Amz-Date"], _AMZ_DATE).replace(tzinfo=UTC)
        seconds = int(fields["X-Amz-Expires"])
    except (binascii.Error, KeyError, ValueError):
        # ``from None`` isn't enough here: the message of a decoding error can quote the input.
        return None
    if not 0 < seconds <= KEY_LIFETIME.total_seconds():
        return None
    return KeyDates(made_at=made_at, expires_at=made_at + timedelta(seconds=seconds))
