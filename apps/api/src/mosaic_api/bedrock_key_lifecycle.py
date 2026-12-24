"""What MOSAIC records about a Bedrock API key's life, and when it has to be renewed.

Nothing here is a secret. A record holds times, outcomes and the AWS role's name, never a key, an
AWS credential or a Key Vault identifier.

A key goes through five steps, and each has its own proof: it was made, stored in Key Vault, the
gateway was asked to read Key Vault again, the gateway read it, and AWS accepted the key. One is
never reported as proof of the next.
"""

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal, NamedTuple

from pydantic import Field, field_validator

from mosaic_api.domain import Entity, MosaicModel

# AWS: a short-term Bedrock key lasts 12 hours, or until the session that made it ends.
KEY_LIFETIME = timedelta(hours=12)
# Microsoft: API Management reads a rotated Key Vault secret within four hours. It gives no setting
# for that, and no figure for how soon a requested refresh lands.
GATEWAY_REFRESH = timedelta(hours=4)
# AWS: a signed request must usually arrive within five minutes of its timestamp.
CLOCK_ALLOWANCE = timedelta(minutes=5)
# The one chosen number: how long Entra, AWS or Key Vault can be out of reach with no risk.
RETRY_WINDOW = timedelta(hours=2)

# A key stored with at least this long left on the old one reaches the gateway in time even if
# every refresh request fails.
SAFE_MARGIN = GATEWAY_REFRESH + CLOCK_ALLOWANCE
# Renewal starts when this much is left.
RENEW_LEAD = SAFE_MARGIN + RETRY_WINDOW

# Key Vault's dates have no fraction of a second.
VAULT_CLOCK_STEP = timedelta(seconds=1)
# Longer than any write of MOSAIC's can still be on its way: the lease it needs lasts a minute.
TURN_ON_SETTLES = timedelta(minutes=2)

_FIRST_RETRIES = tuple(timedelta(minutes=minutes) for minutes in (1, 2, 4, 8))
RETRY_INTERVAL = timedelta(minutes=15)
# How often MOSAIC reads a key it follows, which finds a version someone else stored.
OBSERVE_INTERVAL = timedelta(minutes=15)
# How long what MOSAIC saw stands for how things are. A key that's followed never gets this old.
LOOK_LASTS = 2 * OBSERVE_INTERVAL


def retry_delay(failures: int) -> timedelta:
    """How long to wait after this many failures in a row: 1, 2, 4 and 8 minutes, then 15."""

    index = max(failures, 1) - 1
    return _FIRST_RETRIES[index] if index < len(_FIRST_RETRIES) else RETRY_INTERVAL


class KeyOrigin(StrEnum):
    MOSAIC = "mosaic"
    PASTED = "pasted"
    VAULT = "vault"


class ExpirySource(StrEnum):
    # AWS's answer when MOSAIC signed in to make the key.
    AWS_SESSION = "awsSession"
    # The dates inside the key. The key also ends with its AWS session, which may be sooner.
    KEY_DATES = "keyDates"
    # The expiry date set on the Key Vault secret.
    VAULT_DATE = "vaultDate"


class KeyFailureStep(StrEnum):
    SIGN_IN = "signIn"
    MAKE = "make"
    CHECK = "check"
    STORE = "store"


class KeyCheckAnswer(StrEnum):
    ACCEPTED = "accepted"
    REFUSED = "refused"
    # AWS didn't give an answer about the key: it was out of reach, busy, or didn't know the model.
    NO_ANSWER = "noAnswer"


class BedrockKeyFacts(MosaicModel):
    """One version of an endpoint's key, without the key."""

    # MOSAIC's own name for a key it made, also written on its Key Vault version as a tag, so a
    # restart between storing a key and recording it can still tell which key is in the vault.
    renewal_id: str | None = None
    # The Key Vault version, once MOSAIC has read it. Kept out of every response.
    version: str | None = None
    origin: KeyOrigin
    made_at: datetime | None = None
    stored_at: datetime | None = None
    expires_at: datetime | None = None
    expiry_source: ExpirySource | None = None


def read_after(read_at: datetime | None, moment: datetime | None) -> bool:
    """Whether a read of Key Vault is known to have come after a moment.

    The only place that decides it. Key Vault and API Management give whole seconds, so a read in
    that same second may have come first. Without both times there is nothing to compare.
    """

    return (
        read_at is not None
        and moment is not None
        and read_at >= moment.replace(microsecond=0) + VAULT_CLOCK_STEP
    )


class GatewayKeyEvidence(MosaicModel):
    """What one gateway has done about the current key."""

    gateway_id: str
    named_value: str
    requested_at: datetime | None = None
    request_error: str | None = None
    # When API Management last read the secret successfully. It never says which version it read.
    last_read_at: datetime | None = None
    # What API Management said the last time a read failed, such as a permission problem.
    read_error: str | None = None
    # When API Management last said what's published there. A look that failed doesn't move it.
    observed_at: datetime | None = None
    # Why MOSAIC couldn't ask API Management, when it couldn't.
    observe_error: str | None = None
    # What's published there names another Key Vault secret, or none, so nothing it reads is this
    # key.
    other_secret: bool = False
    # What's published there names one version of this secret that isn't the current key's, and
    # still did after it read Key Vault again. No refresh can bring it the key.
    fixed_version: bool = False
    # When the oldest key it hasn't been seen to read was stored. A later key doesn't reset it.
    waiting_since: datetime | None = None
    # When the last key it's known to have read stops working.
    old_key_ends: datetime | None = None

    @property
    def needs_apply(self) -> bool:
        """Whether only applying what's published there again can bring it the key."""

        return self.other_secret or self.fixed_version

    def read_since(self, stored_at: datetime | None) -> bool:
        """Whether its last read is known to be after the key was stored."""

        return (
            self.read_error is None
            and not self.needs_apply
            and read_after(self.last_read_at, stored_at)
        )


class KeyCheckEvidence(MosaicModel):
    answer: KeyCheckAnswer
    checked_at: datetime
    status_code: int | None = None


class RenewalFailure(MosaicModel):
    """The current run of failed renewals. Cleared by the next key that gets stored."""

    step: KeyFailureStep
    # AWS's or Azure's error code, or a status such as ``HTTP 503``. Never a response body.
    code: str | None = None
    message: str
    remedy: str | None = None
    since: datetime
    last_attempt_at: datetime
    attempts: int = Field(ge=1)
    # None when MOSAIC won't try again on its own, because it can't tell that the key ends.
    next_attempt_at: datetime | None = None


class PendingTurnOn(MosaicModel):
    """Renewal being turned on, saved before the first key is written.

    If MOSAIC stops in between, the key's own name in Key Vault says whether it got there.
    """

    renewal_id: str
    role_arn: str
    actor_object_id: str
    started_at: datetime


class BedrockKeyRecord(Entity):
    """One Bedrock endpoint's key, as MOSAIC last saw it, and whether MOSAIC renews it."""

    entity_type: Literal["bedrockKeyLifecycle"] = "bedrockKeyLifecycle"
    endpoint_id: str
    # Goes up with every save, so of two views of this record the later one is known. A clock can't
    # tell: a view can be put together long after its record was read.
    revision: int = 0
    renews: bool = False
    role_arn: str | None = None
    renews_since: datetime | None = None
    # Changes with every choice someone makes about renewal, so an attempt that began under an
    # earlier choice can tell it was overtaken.
    setting_id: str | None = None
    turning_on: PendingTurnOn | None = None
    key: BedrockKeyFacts | None = None
    # Goes up each time another key takes this one's place. What's gathered about a key while
    # something else is awaited is saved only if this hasn't moved.
    key_serial: int = 0
    gateways: list[GatewayKeyEvidence] = Field(default_factory=list)
    check: KeyCheckEvidence | None = None
    failure: RenewalFailure | None = None
    observed_at: datetime | None = None
    observe_error: str | None = None

    @property
    def followed(self) -> bool:
        """Whether MOSAIC reads this key in the background: one it renews, or may be about to.

        Any other key is read when someone opens its page, looks again or replaces it.
        """

        return self.renews or self.turning_on is not None


class RenewalInUse(NamedTuple):
    """The AWS role that renews a key now, and which turning-on of renewal that is."""

    role_arn: str
    renewal_id: str | None

    @classmethod
    def of(cls, record: "BedrockKeyRecord | None") -> "RenewalInUse | None":
        """None if no role renews the key now."""

        if record is None or not record.renews or record.role_arn is None:
            return None
        return cls(record.role_arn, record.setting_id)


class BedrockKeyStatus(StrEnum):
    NOT_READ = "notRead"
    # What MOSAIC last saw calls for something, and may have been dealt with since.
    NEEDS_LOOK = "needsLook"
    CURRENT = "current"
    EXPIRY_UNKNOWN = "expiryUnknown"
    WAITING_FOR_GATEWAY = "waitingForGateway"
    # A gateway reads another secret, or a fixed version, until what's published is applied again.
    GATEWAY_ELSEWHERE = "gatewayElsewhere"
    GATEWAY_LATE = "gatewayLate"
    RENEW_NOW = "renewNow"
    RENEWING = "renewing"
    RETRYING = "retrying"
    AT_RISK = "atRisk"
    REFUSED = "refused"
    EXPIRED = "expired"


def same_key(one: BedrockKeyFacts | None, other: BedrockKeyFacts) -> bool:
    """Whether two looks were at the same key. The only place that decides it.

    A Key Vault version is one key. MOSAIC's own name for a key stands in only until MOSAIC has
    seen its version: a tag can be copied to another version, and a time can be shared by two.
    """

    if one is None:
        return False
    if one.version is not None and other.version is not None:
        return one.version == other.version
    return one.renewal_id is not None and one.renewal_id == other.renewal_id


def renew_at(facts: BedrockKeyFacts | None) -> datetime | None:
    return facts.expires_at - RENEW_LEAD if facts and facts.expires_at else None


def safe_until(facts: BedrockKeyFacts | None) -> datetime | None:
    return facts.expires_at - SAFE_MARGIN if facts and facts.expires_at else None


def pending_gateways(record: BedrockKeyRecord) -> list[GatewayKeyEvidence]:
    """The gateways not yet known to have read Key Vault since the current key was stored."""

    if record.key is None or record.key.stored_at is None:
        return []
    return [item for item in record.gateways if not item.read_since(record.key.stored_at)]


def refresh_deadline(item: GatewayKeyEvidence, stored_at: datetime | None) -> datetime | None:
    """When a gateway's own refresh should have read a key it still owes a read, at the latest."""

    since = item.waiting_since or stored_at
    return since + SAFE_MARGIN if since else None


def passed_on(
    item: GatewayKeyEvidence, before: BedrockKeyFacts | None
) -> GatewayKeyEvidence:
    """A gateway's evidence once a newer key replaces ``before``.

    One that never read ``before`` has been waiting since then, and still sends an older key. When
    it last read is dropped: that may have been another secret, so it has to be seen again.
    """

    if before is None or item.read_since(before.stored_at):
        waiting_since, ends = None, before.expires_at if before else None
    else:
        waiting_since, ends = item.waiting_since or before.stored_at, item.old_key_ends
    return item.model_copy(update={
        "requested_at": None, "request_error": None, "last_read_at": None, "read_error": None,
        "other_secret": False, "fixed_version": False,
        "waiting_since": waiting_since, "old_key_ends": ends,
    })


_ABOUT_THE_KEY = {
    BedrockKeyStatus.EXPIRED,
    BedrockKeyStatus.REFUSED,
    BedrockKeyStatus.AT_RISK,
    BedrockKeyStatus.RENEW_NOW,
}


def key_status(
    record: BedrockKeyRecord, now: datetime, *, others_write: bool = False
) -> BedrockKeyStatus:
    """The one thing to say about a key.

    A warning needs a recent look where the cause could have gone without MOSAIC knowing. A gateway
    reads on its own. A key is replaced through MOSAIC, unless ``others_write`` its secret.
    """

    status = _last_seen_status(record, now)
    # A look that couldn't see the vault doesn't say whether the key is still there.
    if others_write and status in _ABOUT_THE_KEY and not (
        _recent(record.observed_at, now) and record.observe_error is None
    ):
        return BedrockKeyStatus.NEEDS_LOOK
    return status


def _recent(seen_at: datetime | None, now: datetime) -> bool:
    return seen_at is not None and now - seen_at < LOOK_LASTS


def gateway_status(
    item: GatewayKeyEvidence, stored_at: datetime | None, now: datetime
) -> BedrockKeyStatus | None:
    """What one gateway still owes a key. None once it's known to have read it.

    A gateway reads on its own, so a warning counts only while this gateway said so recently.
    Seeing the key, or another gateway, says nothing new about this one.
    """

    if stored_at is None or item.read_since(stored_at):
        return None
    limits = (refresh_deadline(item, stored_at), item.old_key_ends)
    if item.needs_apply:
        warning = BedrockKeyStatus.GATEWAY_ELSEWHERE
    elif any(limit is not None and now >= limit for limit in limits):
        warning = BedrockKeyStatus.GATEWAY_LATE
    else:
        return BedrockKeyStatus.WAITING_FOR_GATEWAY
    return warning if _recent(item.observed_at, now) else BedrockKeyStatus.NEEDS_LOOK


# Of several gateways, the key's status is about the one furthest from done.
_WORST_FIRST = (
    BedrockKeyStatus.GATEWAY_ELSEWHERE,
    BedrockKeyStatus.GATEWAY_LATE,
    BedrockKeyStatus.NEEDS_LOOK,
    BedrockKeyStatus.WAITING_FOR_GATEWAY,
)


def _last_seen_status(record: BedrockKeyRecord, now: datetime) -> BedrockKeyStatus:
    """What follows from what MOSAIC last saw, worst first."""

    key = record.key
    if key is None:
        return BedrockKeyStatus.NOT_READ
    if key.expires_at is not None and now >= key.expires_at:
        return BedrockKeyStatus.EXPIRED
    if record.check is not None and record.check.answer == KeyCheckAnswer.REFUSED:
        return BedrockKeyStatus.REFUSED
    safe = safe_until(key)
    if safe is not None and now >= safe:
        return BedrockKeyStatus.AT_RISK
    owed = {gateway_status(item, key.stored_at, now) for item in record.gateways}
    for status in _WORST_FIRST:
        if status in owed:
            return status
    due = renew_at(key)
    if record.renews and record.failure is not None and record.failure.next_attempt_at is not None:
        return BedrockKeyStatus.RETRYING
    if due is not None and now >= due:
        return BedrockKeyStatus.RENEWING if record.renews else BedrockKeyStatus.RENEW_NOW
    if key.expires_at is None:
        return BedrockKeyStatus.EXPIRY_UNKNOWN
    return BedrockKeyStatus.CURRENT


class RenewalSwitch(StrEnum):
    ON = "on"
    OFF = "off"
    # MOSAIC never holds a key kept in Azure Government (ADR 0041).
    GOVERNMENT = "government"
    # The key is in a secret the administrator manages, which MOSAIC doesn't write to.
    OWN_SECRET = "ownSecret"


class KeyCheckAvailability(StrEnum):
    AVAILABLE = "available"
    # AWS documents counting tokens with a key only on bedrock-mantle hosts.
    HOST = "host"
    NO_MODEL = "noModel"
    GOVERNMENT = "government"


class BedrockKeyFactsView(MosaicModel):
    origin: KeyOrigin
    made_at: datetime | None = None
    stored_at: datetime | None = None
    expires_at: datetime | None = None
    expiry_source: ExpirySource | None = None


class GatewayKeyView(MosaicModel):
    gateway_id: str
    gateway_name: str
    requested_at: datetime | None = None
    request_error: str | None = None
    last_read_at: datetime | None = None
    read_since_stored: bool = False
    read_error: str | None = None
    observe_error: str | None = None
    other_secret: bool = False
    fixed_version: bool = False
    # It needed attention when MOSAIC last saw its settings, too long ago to say that it still does.
    needs_look: bool = False
    # Set while a read is owed: when its own refresh should have come, and when its old key ends.
    refresh_by: datetime | None = None
    old_key_ends: datetime | None = None


class BedrockKeyView(MosaicModel):
    """A Bedrock endpoint's key as an administrator sees it. Times and outcomes only."""

    endpoint_id: str
    # What makes one view newer than another, in this order. An endpoint that's removed and
    # registered again has the same ID, so ``registered_at`` tells the two apart. Then which record
    # this shows, by when it was made, which is empty until the first save. Then which save of it.
    # ``checked_at`` is only the clock that times count from.
    registered_at: datetime
    recorded_since: datetime | None = None
    revision: int
    # Goes up with each other key in this record. Two keys can be stored in the same second.
    key_serial: int
    status: BedrockKeyStatus
    checked_at: datetime
    renewal: RenewalSwitch
    role_arn: str | None = None
    # Changes each time renewal is turned on, so what was agreed to for one time doesn't carry over.
    renewal_id: str | None = None
    key: BedrockKeyFactsView | None = None
    renew_at: datetime | None = None
    safe_until: datetime | None = None
    gateways: list[GatewayKeyView] = Field(default_factory=list)
    key_check: KeyCheckAvailability
    check: KeyCheckEvidence | None = None
    failure: RenewalFailure | None = None
    observe_error: str | None = None


class RenewalOutcome(StrEnum):
    STORED = "stored"
    FAILED = "failed"
    # Someone changed the key or its renewal while MOSAIC was making one. Theirs stands.
    OVERTAKEN = "overtaken"


class RenewedKeyView(BedrockKeyView):
    """The key after someone asked for a new one, and what came of that request."""

    outcome: RenewalOutcome


class RenewalTurnOn(MosaicModel):
    role_arn: str = Field(min_length=20, max_length=2048)

    @field_validator("role_arn")
    @classmethod
    def trim(cls, value: str) -> str:
        return value.strip()


class AwsRoleSetup(MosaicModel):
    """What to paste in AWS so MOSAIC, and nothing else, can use an endpoint's role."""

    issuer: str
    audience: str
    subject: str
    trust_policy: str
    permissions_policy: str
