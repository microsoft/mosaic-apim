"""Follow every Bedrock endpoint's API key, and renew the ones an administrator turned that on for.

For each key MOSAIC records when it was made, stored and ends, when each gateway last read Key
Vault, and what AWS said about it. It asks a gateway to read Key Vault again when a newer key is
there. With renewal on, it also makes the next key from an AWS role, checks it, and stores it as
the next version of the same Key Vault secret, so nothing published needs a new plan.

A key, an AWS session and an Entra token are held in locals for one step and never recorded,
logged or returned. Failures are recorded as an error code and a sentence MOSAIC wrote.
"""

import asyncio
import json
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable, Coroutine, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

import structlog
from pydantic import SecretStr

from mosaic_api.bedrock_key_lifecycle import (
    OBSERVE_INTERVAL,
    RENEW_LEAD,
    RETRY_INTERVAL,
    TURN_ON_SETTLES,
    VAULT_CLOCK_STEP,
    AwsRoleSetup,
    BedrockKeyFacts,
    BedrockKeyFactsView,
    BedrockKeyRecord,
    BedrockKeyStatus,
    BedrockKeyView,
    ExpirySource,
    GatewayKeyEvidence,
    GatewayKeyView,
    KeyCheckAnswer,
    KeyCheckAvailability,
    KeyCheckEvidence,
    KeyFailureStep,
    KeyOrigin,
    PendingTurnOn,
    RenewalFailure,
    RenewalInUse,
    RenewalOutcome,
    RenewalSwitch,
    RenewedKeyView,
    gateway_status,
    key_status,
    passed_on,
    pending_gateways,
    read_after,
    refresh_deadline,
    renew_at,
    retry_delay,
    safe_until,
    same_key,
)
from mosaic_api.clouds import AzureResourceContext
from mosaic_api.domain import (
    ApiShape,
    AuditEvent,
    BedrockEndpointUrl,
    KeyVaultSecretId,
    ManagementMode,
    ModelEndpoint,
    PublishedResource,
    PublishedResourceKind,
    bedrock_key_id,
    new_id,
    utc_now,
)
from mosaic_api.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    UpstreamAuthorizationError,
    UpstreamError,
    ValidationError,
)
from mosaic_api.integrations.aoai.backend_key_access import KeyVaultLocator
from mosaic_api.integrations.apim.client import ApimClient
from mosaic_api.integrations.apim.writer import ApimWriter
from mosaic_api.integrations.aws_federation import (
    AwsRole,
    AwsRoleSession,
    KeyStepError,
    MosaicIdentity,
)
from mosaic_api.integrations.backend_keys import backend_key_name
from mosaic_api.integrations.bedrock_key_check import can_check_host
from mosaic_api.integrations.bedrock_keys import make_short_term_key, read_key_dates
from mosaic_api.integrations.bedrock_model_list import LIST_STATEMENT
from mosaic_api.integrations.key_vault import (
    MANAGED_BY,
    MANAGED_BY_TAG,
    MODEL_ENDPOINT_TAG,
    DatedKeyStore,
    SecretMaybeStoredError,
)
from mosaic_api.integrations.mcp.credentials import SecretVersion
from mosaic_api.repositories import GatewayRepository, ModelEndpointRepository
from mosaic_api.services.aws_roles import ROLE_SCOPE, makes_bedrock_keys, same_role
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import (
    SCOPE_LEASE_SECONDS,
    endpoint_mutation_scope,
    scope_lease,
)

logger = structlog.get_logger()

KEY_SYSTEM_ACTOR = "system:bedrock-key-renewal"
# When to ask a gateway that hasn't read a key to read it.
Asking = Literal["now", "whenDue", "never"]
RENEWAL_TAG = "mosaicRenewal"
# When the key the tag above names was made, which the key itself says too. A tag copied to another
# key doesn't match it.
RENEWAL_MADE_TAG = "mosaicRenewalMade"
# How long reading a key may take, sign-in included. Like a write, well under the lease's minute.
READ_LIMIT_SECONDS = 20.0
# How long renewing the leases may take, all of them together. The write that follows gets 30
# seconds, so it ends before the first of them can.
LEASE_LIMIT_SECONDS = 20.0
_SAVE_ATTEMPTS = 4
_PARALLEL_ENDPOINTS = 4
# How a pool's last apply names each member it covered (``services.change_review``).
_REVIEWED_MEMBER = re.compile(r"models/[^/]+/members/(?P<backend>[^/]+)/endpoint")


class SignIn(Protocol):
    async def identity(self) -> MosaicIdentity: ...

    async def session(self, role: AwsRole, *, region: str, name: str) -> AwsRoleSession: ...


class KeyCheck(Protocol):
    async def check(
        self, origin: str, key: str, *, model: str, now: datetime
    ) -> KeyCheckEvidence: ...


@dataclass(frozen=True)
class _MadeKey:
    facts: BedrockKeyFacts
    check: KeyCheckEvidence | None
    value: SecretStr = field(repr=False)


class _Unreadable(Exception):
    """MOSAIC couldn't read or describe the secret, said in a sentence that names no secret."""


class _Overtaken(Exception):
    """Someone changed the key or the renewal setting after this attempt began."""

    def __init__(self, reason: str, message: str, *, written: bool = False) -> None:
        super().__init__(message)
        self.reason = reason
        # Whether the new key may have reached Key Vault all the same.
        self.written = written


@dataclass(frozen=True)
class _Attempt:
    """What an attempt to make a key began from. It counts only while both still hold."""

    setting_id: str | None
    version: str | None

    @classmethod
    def of(cls, record: BedrockKeyRecord) -> "_Attempt":
        """Refuses to begin without knowing which key is in the vault.

        Otherwise nothing could tell later that someone had stored a different one.
        """

        if record.observe_error is not None or record.key is None or record.key.version is None:
            raise KeyStepError(
                KeyFailureStep.STORE,
                record.observe_error
                or "MOSAIC couldn't see which key is in Key Vault, so it didn't make another.",
                code="KeyNotRead",
            )
        return cls(record.setting_id, record.key.version)


@dataclass
class _Bindings:
    """Named values on gateways: every one MOSAIC applied, and whose key each is for."""

    applied: set[tuple[str, str]] = field(default_factory=set)
    by_endpoint: dict[str, set[tuple[str, str]]] = field(default_factory=lambda: defaultdict(set))

    def add(self, endpoint_id: str, binding: tuple[str, str]) -> None:
        if binding in self.applied:
            self.by_endpoint[endpoint_id].add(binding)


class _Once[T]:
    """One answer shared by everyone who asks during a pass, fetched when the first one does."""

    def __init__(self, fetch: Callable[[], Coroutine[Any, Any, T]]) -> None:
        self._fetch = fetch
        self._task: asyncio.Task[T] | None = None

    async def get(self) -> T:
        if self._task is None:
            self._task = asyncio.create_task(self._fetch())
        return await self._task


def _settled(record: BedrockKeyRecord, now: datetime) -> bool:
    """Whether a turning-on was left unfinished so long ago that nothing is still doing it."""

    return record.turning_on is not None and (
        now - record.turning_on.started_at >= TURN_ON_SETTLES
    )


def _turned_on(record: BedrockKeyRecord, role_arn: str, now: datetime) -> BedrockKeyRecord:
    return record.model_copy(update={
        "renews": True, "role_arn": role_arn, "renews_since": now, "turning_on": None,
        "setting_id": new_id("setting"),
    })


def _duration(value: timedelta) -> str:
    minutes = max(int(value.total_seconds() // 60), 0)
    return f"{minutes // 60} h {minutes % 60:02d} min"


class BedrockKeyService:
    def __init__(
        self,
        endpoints: ModelEndpointRepository,
        gateways: GatewayRepository,
        *,
        secret_reader: Callable[[str], Awaitable[SecretVersion]],
        key_store: DatedKeyStore | None,
        sign_in: SignIn,
        key_check: KeyCheck,
        client_factory: Callable[[Any], ApimClient],
        writer_factory: Callable[[Any], ApimWriter],
        vault_locator_factory: Callable[[AzureResourceContext], KeyVaultLocator] | None = None,
        billing_roles: Callable[[str], Awaitable[set[str]]] | None = None,
        tenant_id: str,
        clock: Callable[[], datetime] = utc_now,
        pause: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._endpoints = endpoints
        self._gateways = gateways
        self._read_secret = secret_reader
        self._key_store = key_store
        self._sign_in = sign_in
        self._key_check = key_check
        self._client_factory = client_factory
        self._writer_factory = writer_factory
        self._vault_locator_factory = vault_locator_factory
        self._billing_roles = billing_roles
        self._system = Actor(object_id=KEY_SYSTEM_ACTOR, tenant_id=tenant_id)
        self._clock = clock
        self._pause = pause

    # What an administrator sees and does.

    async def list_keys(self, actor: Actor) -> list[BedrockKeyView]:
        # Endpoints first. If one is removed and registered again between the two reads, its new
        # record goes out under the old registration, and the next answer replaces that. The other
        # way round, the old record would pass for the new endpoint's.
        endpoints = await self._endpoints.list_endpoints(actor.tenant_id)
        records = {
            record.endpoint_id: record
            for record in await self._endpoints.list_bedrock_keys(actor.tenant_id)
        }
        names = await self._gateway_names(actor.tenant_id)
        return [
            self._view(endpoint, records.get(endpoint.id) or self._blank(endpoint), names)
            for endpoint in endpoints
            if endpoint.is_bedrock()
        ]

    async def refresh(self, actor: Actor, endpoint_id: str) -> BedrockKeyView:
        """Look at the key in Key Vault, and ask every gateway that hasn't read it to."""

        endpoint = await self._endpoint(actor, endpoint_id)
        await self._observe_key(endpoint)
        await self._observe_gateways(endpoint, asking="now")
        return await self._current_view(endpoint)

    async def look(self, actor: Actor, endpoint_id: str) -> BedrockKeyView:
        """Read the key and its gateways for someone who opened its page.

        Nothing is asked of a gateway. Opening a page changes nothing in Azure.
        """

        endpoint = await self._endpoint(actor, endpoint_id)
        # Something else is recording this key right now, so what's shown is as new.
        with suppress(ConflictError):
            await self._observe_key(endpoint)
            await self._observe_gateways(endpoint, asking="never")
        return await self._current_view(endpoint)

    async def key_changed(self, endpoint: ModelEndpoint) -> None:
        """An administrator just stored a key. Never raises: the key is stored either way."""

        with _no_harm(endpoint):
            record = await self._observe_key(endpoint)
            if record.key is not None and record.key.stored_at is not None:
                # A read in the second the key was stored proves nothing, and nobody asks again
                # for a key MOSAIC doesn't renew. So it asks once that second is over.
                over = record.key.stored_at.replace(microsecond=0) + VAULT_CLOCK_STEP
                wait = (over - self._clock()) / VAULT_CLOCK_STEP
                await self._pause(min(max(wait, 0.0), 1.0))
            await self._observe_gateways(endpoint, asking="now")

    async def check_key(self, actor: Actor, endpoint_id: str) -> BedrockKeyView:
        """Send the key to AWS once, because an administrator asked."""

        endpoint = await self._endpoint(actor, endpoint_id)
        availability = self._check_availability(endpoint)
        if availability != KeyCheckAvailability.AVAILABLE:
            raise ConflictError(
                {
                    KeyCheckAvailability.HOST: (
                        "MOSAIC can't check a key on this host. AWS documents a check that runs "
                        "no model only on bedrock-mantle hosts."
                    ),
                    KeyCheckAvailability.NO_MODEL: (
                        "Declare a model on this endpoint first. The check names one."
                    ),
                    KeyCheckAvailability.GOVERNMENT: (
                        "MOSAIC never reads a key kept in Azure Government, so it can't send it "
                        "to AWS."
                    ),
                }[availability],
                details={"id": endpoint.id, "reason": str(availability)},
            )
        record = await self._observe_key(endpoint)
        if record.key is None or record.observe_error is not None:
            raise ConflictError(
                record.observe_error or "MOSAIC couldn't read the key from Key Vault.",
                details={"id": endpoint.id, "reason": "keyUnreadable"},
            )
        uri = await self._secret(endpoint)
        assert uri is not None
        secret = await self._read_secret(uri.versionless)
        answer = await self._ask_aws(endpoint, secret.value)
        version = secret.version
        del secret

        def checked(current: BedrockKeyRecord) -> BedrockKeyRecord:
            # A key stored since then hasn't been checked, so the answer isn't about it.
            if current.key is None or version is None or current.key.version != version:
                return current
            return current.model_copy(update={"check": answer})

        assert answer is not None
        await self._change(
            endpoint, checked,
            self._audit(actor, "bedrockKey.checked", endpoint, {"answer": str(answer.answer)}),
        )
        return await self._current_view(endpoint)

    async def role_setup(
        self, actor: Actor, endpoint_id: str, role_arn: str | None = None
    ) -> AwsRoleSetup:
        """The two policies an endpoint's AWS role needs, written for MOSAIC's own identity."""

        endpoint = await self._endpoint(actor, endpoint_id)
        self._require_renewable(endpoint)
        region = BedrockEndpointUrl.parse(str(endpoint.endpoint)).region
        account = "<AWS account ID>"
        role = self._role(role_arn, region) if role_arn else None
        if role is not None:
            account = role.account
        # Reading AWS's model list counts only for the role and the renewal it was agreed to for.
        agreed = endpoint.model_list if endpoint.reads_model_list() else None
        renewal = RenewalInUse.of(
            await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
        )
        reads_list = (
            role is not None
            and agreed is not None
            and renewal is not None
            and renewal == (agreed.role_arn, agreed.renewal_id)
            and renewal.role_arn == role.arn
        )
        try:
            identity = await self._sign_in.identity()
        except KeyStepError as error:
            raise _as_upstream(error) from None
        return AwsRoleSetup(
            issuer=identity.issuer,
            audience=identity.audience,
            subject=identity.subject,
            trust_policy=json.dumps(trust_policy(identity, account, region), indent=2),
            permissions_policy=json.dumps(
                permissions_policy(endpoint, account, region, reads_list=reads_list),
                indent=2,
            ),
        )

    async def turn_on(self, actor: Actor, endpoint_id: str, role_arn: str) -> BedrockKeyView:
        """Make and store a first key from the role, and renew from then on.

        Nothing is turned on, and the current key is left alone, unless that first key works.
        """

        endpoint = await self._endpoint(actor, endpoint_id)
        self._require_renewable(endpoint)
        region = BedrockEndpointUrl.parse(str(endpoint.endpoint)).region
        role = self._role(role_arn, region)
        await self._require_free(endpoint, role)
        record = await self._observe_key(endpoint)
        try:
            attempt = _Attempt.of(record)
            made = await self._make(endpoint, role)
            # Again under a lease, so two endpoints can't take one role at the same moment.
            async with scope_lease(self._gateways, actor.tenant_id, ROLE_SCOPE) as owner:
                await self._require_free(endpoint, role)
                await self._store(
                    actor, endpoint, made, attempt, turn_on=role, holding=((ROLE_SCOPE, owner),)
                )
        except _Overtaken as error:
            raise ConflictError(
                f"{error} " + (
                    "Check this key's status, then try again." if error.written
                    else "Nothing was changed. Try again."
                ),
                details={"id": endpoint.id, "reason": "overtaken"},
            ) from None
        except KeyStepError as error:
            raise _as_upstream(error) from None
        # The key is stored and renewal is on, whatever the gateways say.
        with _no_harm(endpoint):
            await self._observe_gateways(endpoint, asking="now")
        return await self._current_view(endpoint)

    async def turn_off(self, actor: Actor, endpoint_id: str) -> BedrockKeyView:
        """Stop renewing. The current key stays.

        Under the lease a key is stored with, so once this answers, no attempt that had already
        begun can store one.
        """

        endpoint = await self._endpoint(actor, endpoint_id)
        async with scope_lease(
            self._gateways, actor.tenant_id, endpoint_mutation_scope(endpoint.id),
            busy_message="MOSAIC is storing a key for this endpoint. Try again in a moment.",
        ):
            await self._change(
                endpoint,
                lambda current: current.model_copy(update={
                    "renews": False, "role_arn": None, "renews_since": None, "failure": None,
                    "turning_on": None, "setting_id": new_id("setting"),
                }),
                self._audit(actor, "bedrockKey.renewalTurnedOff", endpoint),
            )
        return await self._current_view(endpoint)

    async def renew_now(self, actor: Actor, endpoint_id: str) -> RenewedKeyView:
        """Try to make a new key at once. A failure is recorded and shown, like a scheduled one."""

        endpoint = await self._endpoint(actor, endpoint_id)
        self._require_renewable(endpoint)
        record = await self._observe_key(endpoint)
        if not record.renews or record.role_arn is None:
            raise ConflictError(
                "Turn on automatic renewal first. MOSAIC makes a key from the AWS role you name "
                "there.",
                details={"id": endpoint.id, "reason": "renewalOff"},
            )
        outcome = await self._renew(actor, endpoint, record)
        with _no_harm(endpoint):
            await self._observe_gateways(endpoint, asking="now")
        view = await self._current_view(endpoint)
        return RenewedKeyView(**view.model_dump(by_alias=False), outcome=outcome)

    # What the background worker does, once a minute.

    async def run_once(self) -> None:
        """Follow the keys MOSAIC renews. Any other is read when someone looks at it."""

        tenant = self._system.tenant_id
        followed = {
            record.endpoint_id
            for record in await self._endpoints.list_bedrock_keys(tenant) if record.followed
        }
        if not followed:
            return
        limit = asyncio.Semaphore(_PARALLEL_ENDPOINTS)
        # Listed at most once a pass, and only if some endpoint needs it.
        bindings = _Once(lambda: self._bindings(tenant))

        async def follow(endpoint: ModelEndpoint) -> None:
            async with limit:
                try:
                    await self._follow(endpoint, bindings)
                except Exception as error:
                    # One endpoint's trouble never stops the others. Logged without a traceback,
                    # whose frames could hold a key.
                    logger.warning(
                        "bedrock_key_follow_failed",
                        endpoint_id=endpoint.id,
                        error_type=type(error).__name__,
                    )

        await asyncio.gather(*(
            follow(endpoint)
            for endpoint in await self._endpoints.list_endpoints(tenant)
            if endpoint.id in followed and endpoint.is_bedrock()
        ))

    async def _follow(
        self, endpoint: ModelEndpoint, bindings: "_Once[_Bindings]"
    ) -> None:
        now = self._clock()
        record = await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
        due = record is not None and self._renewal_due(record, now)
        looked = record.observed_at if record is not None else None
        rechecked = endpoint.access.checked_at
        stale = (
            looked is None
            or now - looked >= OBSERVE_INTERVAL
            or (rechecked is not None and rechecked > looked)
            or (record is not None and _settled(record, now))
        )
        if stale or due:
            # Before a renewal too: after a restart, the vault may hold a key made just before it.
            record = await self._observe_key(endpoint)
            due = self._renewal_due(record, self._clock())
        assert record is not None
        if due and self._renewal_switch(endpoint, record) == RenewalSwitch.ON:
            await self._renew(self._system, endpoint, record)
            stale = True
        if stale or pending_gateways(record):
            await self._observe_gateways(endpoint, bindings=bindings)

    @staticmethod
    def _renewal_due(record: BedrockKeyRecord, now: datetime) -> bool:
        if not record.renews or record.role_arn is None:
            return False
        # A pasted key that doesn't say when it ends is left alone until someone asks, whatever
        # failed before: MOSAIC can't tell that it needs replacing, and it may be there because
        # renewal wasn't working.
        due = renew_at(record.key)
        if due is None or now < due:
            return False
        again = record.failure.next_attempt_at if record.failure else None
        return again is None or now >= again

    # Renewing.

    async def _renew(
        self, actor: Actor, endpoint: ModelEndpoint, record: BedrockKeyRecord
    ) -> RenewalOutcome:
        """Make and store a key, or record why not. Says which of them happened."""

        assert record.role_arn is not None
        region = BedrockEndpointUrl.parse(str(endpoint.endpoint)).region
        attempt = _Attempt(record.setting_id, record.key.version if record.key else None)
        try:
            attempt = _Attempt.of(record)
            made = await self._make(endpoint, AwsRole.parse(record.role_arn, region=region))
            await self._store(actor, endpoint, made, attempt)
            return RenewalOutcome.STORED
        except _Overtaken as error:
            # Someone changed the key or the setting meanwhile. Theirs stands, and nothing failed.
            logger.info(
                "bedrock_key_renewal_overtaken", endpoint_id=endpoint.id, reason=error.reason
            )
            return RenewalOutcome.OVERTAKEN
        except KeyStepError as error:
            return await self._failed(actor, endpoint, error, attempt)
        except ConflictError:
            return await self._failed(
                actor, endpoint,
                KeyStepError(
                    KeyFailureStep.STORE,
                    "Another change to this endpoint was in progress, so MOSAIC didn't store the "
                    "new key.",
                    code="Busy",
                ),
                attempt,
            )
        except Exception as error:
            return await self._failed(
                actor, endpoint,
                KeyStepError(
                    KeyFailureStep.MAKE, "MOSAIC couldn't make a new key.",
                    code=type(error).__name__,
                ),
                attempt,
            )

    async def _make(self, endpoint: ModelEndpoint, role: AwsRole) -> _MadeKey:
        """A new key that AWS hasn't refused. Nothing is stored yet."""

        region = BedrockEndpointUrl.parse(str(endpoint.endpoint)).region
        session = await self._sign_in.session(
            role, region=region, name=f"mosaic-bedrock-{endpoint.id[-12:]}"
        )
        now = self._clock()
        left = session.ends_at - now
        if left <= RENEW_LEAD:
            # A key this short would be due for renewal the moment it was stored, and one shorter
            # than the gateway's refresh would leave a gap.
            raise KeyStepError(
                KeyFailureStep.SIGN_IN,
                f"AWS gave MOSAIC a session of {_duration(left)}. A key has to last longer than "
                f"{_duration(RENEW_LEAD)} to reach the gateway in time.",
                code="SessionTooShort",
                remedy="Set the role's maximum session duration to 12 hours.",
            )
        value, expires_at = make_short_term_key(
            session.credentials, region=region, now=now, session_ends=session.ends_at
        )
        del session
        check = await self._ask_aws(endpoint, value)
        if check is not None and check.answer == KeyCheckAnswer.REFUSED:
            raise KeyStepError(
                KeyFailureStep.CHECK,
                "AWS refused the new key, so MOSAIC kept the one in use.",
                code=f"HTTP {check.status_code}" if check.status_code else None,
                remedy=(
                    "Check that the role's permissions policy covers this endpoint's region and "
                    "models, and allows short-term keys and counting tokens."
                ),
            )
        return _MadeKey(
            BedrockKeyFacts(
                renewal_id=new_id("renewal"),
                origin=KeyOrigin.MOSAIC,
                made_at=now.replace(microsecond=0),
                expires_at=expires_at,
                expiry_source=ExpirySource.AWS_SESSION,
            ),
            check,
            value,
        )

    async def _store(
        self,
        actor: Actor,
        endpoint: ModelEndpoint,
        made: _MadeKey,
        attempt: "_Attempt",
        *,
        turn_on: AwsRole | None = None,
        holding: tuple[tuple[str, str], ...] = (),
    ) -> None:
        """Write the key as the secret's next version, unless this attempt was overtaken.

        Everything is under the lease that Replace API key, removing the endpoint and turning
        renewal off also take. A lease runs out after a minute, and Key Vault can't be asked to
        write only if one still holds. So the lease is renewed right before the write, which fails
        if anyone else could have had it, and the write is given half of it. It's checked again
        after, and what's recorded then is what Key Vault holds rather than what was written.
        """

        scope = endpoint_mutation_scope(endpoint.id)
        async with scope_lease(self._gateways, endpoint.tenant_id, scope) as owner:
            leases = (*holding, (scope, owner))
            current = await self._endpoints.get_endpoint(endpoint.tenant_id, endpoint.id)
            secret = await self._secret(current) if current is not None else None
            if current is None or secret is None or self._key_store is None:
                raise KeyStepError(
                    KeyFailureStep.STORE,
                    "MOSAIC can't reach the Key Vault secret it keeps this endpoint's key in.",
                )
            record = await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
            if (record.setting_id if record else None) != attempt.setting_id or (
                turn_on is None and not (record and record.renews)
            ):
                raise _Overtaken("setting", "Someone changed automatic renewal meanwhile.")
            try:
                newest = await self._facts(current)
            except _Unreadable as error:
                raise KeyStepError(KeyFailureStep.STORE, str(error)) from None
            if newest.version != attempt.version:
                await self._observe_key(endpoint)
                raise _Overtaken(
                    "key", "Someone replaced this key while MOSAIC was making one."
                )
            # Before the plan is saved too: once the lease may be someone else's, saving one could
            # replace theirs, or keep a role taken for nothing.
            await self._keep(endpoint.tenant_id, leases, written=False)
            if turn_on is not None:
                pending = PendingTurnOn(
                    renewal_id=str(made.facts.renewal_id),
                    role_arn=turn_on.arn,
                    actor_object_id=actor.object_id,
                    started_at=self._clock(),
                )
                await self._change(
                    endpoint,
                    lambda now: now.model_copy(update={"turning_on": pending})
                    if now.setting_id == attempt.setting_id else None,
                )
                try:
                    # And after it, so nothing slow lies between this and the write.
                    await self._keep(endpoint.tenant_id, leases, written=False)
                except _Overtaken:
                    await self._drop_plan(endpoint, made)
                    raise
            assert made.facts.made_at is not None
            tags = {
                MANAGED_BY_TAG: MANAGED_BY,
                MODEL_ENDPOINT_TAG: endpoint.id,
                RENEWAL_TAG: str(made.facts.renewal_id),
                RENEWAL_MADE_TAG: made.facts.made_at.isoformat(),
            }
            failed: DomainError | None = None
            try:
                await self._key_store.put(
                    secret, made.value, tags=tags, expires_at=made.facts.expires_at
                )
            except DomainError as error:
                failed = error
            try:
                await self._keep(endpoint.tenant_id, leases, written=True)
                facts = await self._landed(current, made, attempt, failed)
                await self._keep(endpoint.tenant_id, leases, written=True)

                def stored(record: BedrockKeyRecord) -> BedrockKeyRecord | None:
                    # A look at the vault may have recorded this very key already. Anything else
                    # that moved is someone's choice, made after the lease could no longer keep it
                    # out.
                    known = record.key
                    if record.setting_id != attempt.setting_id or not (
                        same_key(known, facts)
                        or (known.version if known else None) == attempt.version
                    ):
                        return None
                    now = self._clock()
                    changed = self._merged(record, facts).model_copy(
                        update={"check": made.check, "failure": None, "observed_at": now}
                    )
                    return changed if turn_on is None else _turned_on(changed, turn_on.arn, now)

                recorded = await self._change(
                    endpoint, stored,
                    self._audit(
                        actor,
                        "bedrockKey.renewalTurnedOn" if turn_on else "bedrockKey.renewed",
                        endpoint,
                        _ends(facts),
                    ),
                )
                if not same_key(recorded.key, facts) or (
                    turn_on is not None and recorded.role_arn != turn_on.arn
                ):
                    raise _Overtaken(
                        "setting", "Someone changed this endpoint while MOSAIC was storing a key.",
                        written=True,
                    )
            except _Overtaken:
                with suppress(ConflictError):
                    seen = await self._observe_key(endpoint)
                    ours = seen.key is not None and seen.key.renewal_id == made.facts.renewal_id
                    if failed is None and not ours:
                        # Someone's newer key is on top of it, and MOSAIC's version is still there.
                        await self._change(
                            endpoint, lambda record: record,
                            self._audit(
                                self._system, "bedrockKey.storedAndReplaced", endpoint,
                                _ends(made.facts),
                            ),
                        )
                raise

    async def _keep(
        self, tenant_id: str, leases: tuple[tuple[str, str], ...], *, written: bool
    ) -> None:
        """Hold the leases for another full minute, or stop if any of them was lost.

        An answer that comes late may be about a lease that's nearly over, so it counts as lost.
        """

        try:
            async with asyncio.timeout(LEASE_LIMIT_SECONDS):
                for scope, owner in leases:
                    await self._gateways.renew_scope_lease(
                        tenant_id, scope, owner, lease_seconds=SCOPE_LEASE_SECONDS
                    )
        except (ConflictError, TimeoutError):
            raise _Overtaken(
                "lease",
                "Storing the key took too long, and someone may have changed this endpoint "
                "meanwhile.",
                written=written,
            ) from None

    async def _landed(
        self,
        endpoint: ModelEndpoint,
        made: _MadeKey,
        attempt: "_Attempt",
        failed: DomainError | None,
    ) -> BedrockKeyFacts:
        """What Key Vault holds after a write: this key, with the version and time it gave it.

        Raises when it holds another one instead. A write whose answer was lost may still arrive,
        so that failure never claims that nothing changed, and a plan to turn renewal on is kept.
        ``_settle`` finishes it if the key turns up, or drops it.
        """

        unsure = isinstance(failed, SecretMaybeStoredError)
        unseen = made.facts.model_copy(update={"stored_at": self._clock()})
        try:
            newest = await self._facts(endpoint)
        except _Unreadable:
            if failed is None:
                # It's there. The next look fills in its version and Key Vault's own time.
                return unseen
        else:
            if newest.renewal_id == made.facts.renewal_id:
                return newest
            if newest.version != attempt.version:
                raise _Overtaken(
                    "key", "Someone replaced this key while MOSAIC was storing one.", written=True
                )
            if failed is None:
                return unseen
        if not unsure:
            await self._drop_plan(endpoint, made)
            raise KeyStepError(
                KeyFailureStep.STORE, str(failed), code=type(failed).__name__
            ) from None
        raise KeyStepError(
            KeyFailureStep.STORE,
            "MOSAIC couldn't tell whether Key Vault stored the new key.",
            code=type(failed).__name__,
            remedy="If it did, MOSAIC finishes this by itself within a few minutes.",
            certain=False,
        ) from None

    async def _drop_plan(self, endpoint: ModelEndpoint, made: _MadeKey) -> None:
        """Forget that this attempt was turning renewal on. Never someone else's plan."""

        def dropped(record: BedrockKeyRecord) -> BedrockKeyRecord | None:
            plan = record.turning_on
            if plan is None or plan.renewal_id != made.facts.renewal_id:
                return None
            return record.model_copy(update={"turning_on": None})

        await self._change(endpoint, dropped)

    async def _failed(
        self, actor: Actor, endpoint: ModelEndpoint, error: KeyStepError, attempt: "_Attempt"
    ) -> RenewalOutcome:
        """Record why an attempt failed, on the key and the setting it was made for."""

        now = self._clock()
        logger.warning(
            "bedrock_key_renewal_failed",
            endpoint_id=endpoint.id, step=str(error.step), code=error.code,
        )

        def failed(record: BedrockKeyRecord) -> BedrockKeyRecord | None:
            if (
                not record.renews
                or record.setting_id != attempt.setting_id
                or (record.key.version if record.key else None) != attempt.version
            ):
                return None
            attempts = (record.failure.attempts if record.failure else 0) + 1
            due = renew_at(record.key)
            return record.model_copy(update={"failure": RenewalFailure(
                step=error.step,
                code=error.code,
                message=error.message,
                remedy=error.remedy,
                since=record.failure.since if record.failure else now,
                last_attempt_at=now,
                attempts=attempts,
                next_attempt_at=max(now + retry_delay(attempts), due) if due else None,
            )})

        def first(record: BedrockKeyRecord) -> AuditEvent | None:
            # The first failure of a run is audited, not every retry.
            if record.failure is not None:
                return None
            return self._audit(
                actor, "bedrockKey.renewalFailed", endpoint,
                {"step": str(error.step), "code": error.code},
            )

        record = await self._change(endpoint, failed, first)
        ours = record.failure is not None and record.failure.last_attempt_at == now
        return RenewalOutcome.FAILED if ours else RenewalOutcome.OVERTAKEN

    # Observing. Nothing here changes a key.

    async def _observe_key(self, endpoint: ModelEndpoint) -> BedrockKeyRecord:
        """Record what the vault holds now.

        The record is read before the vault, and saved only if it's still the same one. If
        something was recorded in between, both are read again: what the vault said earlier may be
        about the key before.
        """

        for attempt in range(_SAVE_ATTEMPTS):
            stored = await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
            record = stored or self._blank(endpoint)
            audit: AuditEvent | None = None
            try:
                facts = await self._facts(endpoint)
            except _Unreadable as error:
                seen = record.model_copy(
                    update={"observe_error": str(error), "observed_at": self._clock()}
                )
            else:
                seen, audit = self._settle(endpoint, self._merged(record, facts), facts)
                known = record.key.renewal_id if record.key else None
                if audit is None and facts.renewal_id not in {None, known}:
                    # MOSAIC wrote this key and couldn't record it: it stopped, lost the answer or
                    # was overtaken.
                    audit = self._audit(
                        self._system, "bedrockKey.found", endpoint, _ends(facts)
                    )
            if stored is None and not await self._endpoints.get_endpoint(
                endpoint.tenant_id, endpoint.id
            ):
                return seen
            try:
                return await self._save(seen, audit)
            except ConflictError:
                if attempt + 1 == _SAVE_ATTEMPTS:
                    raise
        raise AssertionError("unreachable")

    def _settle(
        self, endpoint: ModelEndpoint, record: BedrockKeyRecord, facts: BedrockKeyFacts
    ) -> tuple[BedrockKeyRecord, AuditEvent | None]:
        """Finish turning renewal on, or give it up, after MOSAIC stopped in the middle."""

        now = self._clock()
        pending = record.turning_on
        if pending is None or not _settled(record, now):
            return record, None
        if facts.renewal_id != pending.renewal_id:
            return record.model_copy(update={"turning_on": None}), None
        return _turned_on(record, pending.role_arn, now), self._audit(
            Actor(object_id=pending.actor_object_id, tenant_id=endpoint.tenant_id),
            "bedrockKey.renewalTurnedOn", endpoint,
            {**_ends(facts), "finishedAfterRestart": True},
        )

    def _merged(self, record: BedrockKeyRecord, facts: BedrockKeyFacts) -> BedrockKeyRecord:
        """The record with what the vault holds now. A different version starts its proofs over."""

        seen: dict[str, object] = {"observed_at": self._clock(), "observe_error": None}
        known = record.key
        if known is not None and same_key(known, facts):
            # What MOSAIC knew stays where the vault says nothing. The end date doesn't: someone
            # can take it off the secret, and then nobody knows it.
            kept = {
                name: getattr(facts, name) or getattr(known, name)
                for name in ("version", "made_at", "stored_at")
            }
            failure = record.failure
            if failure is not None and facts.expires_at is None:
                # Nothing is due any more, so nothing is tried again by itself.
                failure = failure.model_copy(update={"next_attempt_at": None})
            return record.model_copy(update={
                **seen, "key": facts.model_copy(update=kept), "failure": failure,
            })
        return record.model_copy(update={
            **seen,
            "key": facts,
            "key_serial": record.key_serial + 1,
            "check": None,
            # It was about the key before.
            "failure": None,
            "gateways": [passed_on(item, known) for item in record.gateways],
        })

    async def _facts(self, endpoint: ModelEndpoint) -> BedrockKeyFacts:
        secret = await self._secret(endpoint)
        if secret is None:
            raise _Unreadable("MOSAIC doesn't know which Key Vault secret holds this key.")
        if endpoint.azure_cloud == "government":
            try:
                async with asyncio.timeout(READ_LIMIT_SECONDS):
                    return await self._government_facts(endpoint, secret)
            except TimeoutError:
                raise _Unreadable(
                    f"MOSAIC couldn't see when the key in Key Vault {secret.vault_name} was stored."
                ) from None
        try:
            async with asyncio.timeout(READ_LIMIT_SECONDS):
                found = await self._read_secret(secret.versionless)
        except UpstreamAuthorizationError:
            raise _Unreadable(
                f"MOSAIC isn't allowed to read the key from Key Vault {secret.vault_name}."
            ) from None
        except ValidationError:
            raise _Unreadable(
                f"The key is missing from Key Vault {secret.vault_name}, or empty."
            ) from None
        except (DomainError, TimeoutError):
            raise _Unreadable(
                f"MOSAIC couldn't reach Key Vault {secret.vault_name}."
            ) from None
        dates = read_key_dates(found.value.get_secret_value())
        renewal_id = found.tags.get(RENEWAL_TAG)
        if dates is None or found.tags.get(RENEWAL_MADE_TAG) != dates.made_at.isoformat():
            # The tags came from another version, so they don't describe this key.
            renewal_id = None
        if renewal_id is not None:
            ends = [
                (found.expires_at, ExpirySource.AWS_SESSION),
                (dates.expires_at if dates else None, ExpirySource.AWS_SESSION),
            ]
        else:
            ends = [
                (dates.expires_at if dates else None, ExpirySource.KEY_DATES),
                (found.expires_at, ExpirySource.VAULT_DATE),
            ]
        known = [(when, source) for when, source in ends if when is not None]
        expires_at, source = min(known, key=lambda item: item[0]) if known else (None, None)
        return BedrockKeyFacts(
            renewal_id=renewal_id,
            version=found.version,
            origin=(
                KeyOrigin.MOSAIC if renewal_id is not None
                else KeyOrigin.PASTED if endpoint.key_stored_by_mosaic
                else KeyOrigin.VAULT
            ),
            made_at=dates.made_at if dates else None,
            stored_at=found.created_at,
            expires_at=expires_at,
            expiry_source=source,
        )

    async def _government_facts(
        self, endpoint: ModelEndpoint, secret: KeyVaultSecretId
    ) -> BedrockKeyFacts:
        """From Resource Manager, which never returns a secret's value (ADR 0041)."""

        locator = (
            self._vault_locator_factory(
                AzureResourceContext(endpoint.azure_cloud, endpoint.azure_connection_id)
            )
            if self._vault_locator_factory is not None else None
        )
        vault_id = await locator.locate(secret.vault_name) if locator is not None else None
        dates = (
            await locator.client(vault_id).secret_dates(secret.secret_name)
            if locator is not None and vault_id is not None else None
        )
        if dates is None:
            raise _Unreadable(
                f"MOSAIC couldn't see when the key in Key Vault {secret.vault_name} was stored."
            )
        return BedrockKeyFacts(
            version=dates.version,
            origin=KeyOrigin.VAULT,
            stored_at=dates.stored_at,
            expires_at=dates.expires_at,
            expiry_source=ExpirySource.VAULT_DATE if dates.expires_at else None,
        )

    async def _observe_gateways(
        self,
        endpoint: ModelEndpoint,
        *,
        asking: Asking = "whenDue",
        bindings: "_Once[_Bindings] | None" = None,
    ) -> None:
        record = await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
        if record is None or record.key is None:
            return
        key = record.key
        known = {(item.gateway_id, item.named_value): item for item in record.gateways}
        listed = await (bindings.get() if bindings else self._bindings(endpoint.tenant_id))
        # What MOSAIC saw reading this key still does while it's applied, whatever is saved now.
        live = listed.by_endpoint.get(endpoint.id, set()) | (known.keys() & listed.applied)
        secret = await self._secret(endpoint)
        found = await asyncio.gather(*(
            self._gateway_evidence(
                endpoint.tenant_id,
                known.get(binding)
                or GatewayKeyEvidence(gateway_id=binding[0], named_value=binding[1]),
                key,
                secret,
                asking=asking,
            )
            for binding in sorted(live)
        ))

        def observed(current: BedrockKeyRecord) -> BedrockKeyRecord | None:
            if current.key_serial != record.key_serial:
                # About the key before. The one there now is looked at on its own.
                return None
            later = {(item.gateway_id, item.named_value): item for item in current.gateways}
            return current.model_copy(update={"gateways": [
                _newer(later.get((item.gateway_id, item.named_value)), item) for item in found
            ]})

        await self._change(endpoint, observed)

    async def _gateway_evidence(
        self,
        tenant_id: str,
        item: GatewayKeyEvidence,
        key: BedrockKeyFacts,
        secret: KeyVaultSecretId | None,
        *,
        asking: Asking,
    ) -> GatewayKeyEvidence:
        gateway = await self._gateways.get_gateway(tenant_id, item.gateway_id)
        if gateway is None:
            return item
        client = self._client_factory(gateway.arm_resource())
        item = await self._read_named_value(client, item, secret, key.version, key.stored_at)
        now = self._clock()
        if item.waiting_since is not None and item.read_since(item.waiting_since):
            # It read a key stored before this one, so the wait for this one starts with it. It
            # sends that key now, and MOSAIC no longer knows when that one ends.
            item = item.model_copy(update={"waiting_since": None, "old_key_ends": None})
        if item.read_since(key.stored_at):
            return item.model_copy(update={"waiting_since": None, "old_key_ends": None})
        if item.needs_apply:
            # Reading what it names again wouldn't bring this key.
            return item
        # A read in the very second the key was stored could be from before it. Asking again
        # settles that at once, where a gateway that hasn't read at all gets time to.
        unclear = (
            item.last_read_at is not None
            and key.stored_at is not None
            and item.last_read_at >= key.stored_at.replace(microsecond=0)
        )
        waited = item.requested_at is None or now - item.requested_at >= RETRY_INTERVAL
        if asking == "never" or not (asking == "now" or waited or unclear):
            return item
        if gateway.management_mode != ManagementMode.MANAGE:
            return item.model_copy(update={
                "request_error": "MOSAIC only reads this gateway, so it can't ask it."
            })
        try:
            await self._writer_factory(gateway.arm_resource()).refresh_named_value(
                item.named_value
            )
        except UpstreamAuthorizationError:
            return item.model_copy(update={
                "request_error": "MOSAIC's role on this gateway doesn't let it ask."
            })
        except DomainError:
            return item.model_copy(update={
                "request_error": "This gateway's management API didn't accept the request."
            })
        asked = item.model_copy(update={"requested_at": now, "request_error": None})
        asked = await self._read_named_value(client, asked, secret, key.version, key.stored_at)
        return (
            asked.model_copy(update={"waiting_since": None, "old_key_ends": None})
            if asked.read_since(key.stored_at) else asked
        )

    async def _read_named_value(
        self,
        client: ApimClient,
        item: GatewayKeyEvidence,
        secret: KeyVaultSecretId | None,
        version: str | None,
        stored_at: datetime | None,
    ) -> GatewayKeyEvidence:
        now = self._clock()
        try:
            found = await client.get_named_value(item.named_value)
        except DomainError:
            return item.model_copy(update={
                "observe_error": "MOSAIC couldn't read this gateway's settings.",
            })
        properties = (found or {}).get("properties")
        vault = properties.get("keyVault") if isinstance(properties, dict) else None
        # A read counts only while what's published names this very secret. So every answer starts
        # from nothing proven, and only one that names it gives a read or keeps an earlier one.
        unproven = item.model_copy(update={
            "observed_at": now, "observe_error": None,
            "other_secret": False, "fixed_version": False,
            "last_read_at": None, "read_error": None,
        })
        if found is None or (isinstance(properties, dict) and vault is None):
            # Deleted, or a plain value now. It reads no secret at all.
            return unproven.model_copy(update={"other_secret": True})
        vault = vault if isinstance(vault, dict) else {}
        named = _secret_named(vault.get("secretIdentifier"))
        if named is None or secret is None:
            return unproven.model_copy(update={
                "observed_at": item.observed_at,
                "observe_error": "This gateway didn't say which Key Vault secret it reads.",
            })
        # Key Vault doesn't tell upper case from lower in a secret's name.
        if named.versionless.casefold() != secret.versionless.casefold():
            return unproven.model_copy(update={"other_secret": True})
        status = vault.get("lastStatus")
        status = status if isinstance(status, dict) else {}
        code = status.get("code")
        code = code.strip() if isinstance(code, str) else ""
        worked = code.casefold() == "success"
        read_at = _azure_time(status.get("timeStampUtc")) if worked else None
        # The code alone. The message beside it can name the secret.
        error = "".join(ch for ch in code if ch.isprintable())[:80] if not worked else ""
        if named.version not in {None, version}:
            # The version may be only what it read last, or fixed by hand. It's fixed if it's still
            # named after a later read, either the one MOSAIC asked for or, where MOSAIC can't ask,
            # the gateway's own.
            since = item.requested_at or (stored_at if item.request_error else None)
            return unproven.model_copy(update={
                "fixed_version": version is not None and read_after(read_at, since),
                "read_error": error or None,
            })
        return unproven.model_copy(update={
            "last_read_at": read_at or item.last_read_at,
            "read_error": error or (None if worked else item.read_error),
        })

    async def _bindings(self, tenant_id: str) -> "_Bindings":
        """Which gateways read which endpoint's key, from what MOSAIC has applied to them.

        A pool's members can be changed without applying, and the gateway goes on serving the ones
        from before. So its last apply counts beside what's saved, for as long as what it created
        for a member is there.
        """

        found = _Bindings()
        for publication in await self._gateways.list_publications(tenant_id):
            found.applied |= _named_values(publication.gateway_id, publication.resources)
            if publication.backend_key_name is not None:
                found.add(
                    publication.model_endpoint_id,
                    (publication.gateway_id, publication.backend_key_name),
                )
        for pool in await self._gateways.list_model_pools(tenant_id):
            found.applied |= _named_values(pool.gateway_id, pool.resources)
            members = {
                (member.model_endpoint_id, member.backend_name)
                for model in pool.models for member in model.members
            }
            for review in pool.applied_review.fields if pool.applied_review else ():
                if match := _REVIEWED_MEMBER.fullmatch(review.key):
                    members.add((review.value, match["backend"]))
            for endpoint_id, backend in members:
                found.add(endpoint_id, (pool.gateway_id, backend_key_name(backend)))
        return found

    # Shared pieces.

    async def _ask_aws(self, endpoint: ModelEndpoint, value: SecretStr) -> KeyCheckEvidence | None:
        """What AWS says about a key, or None where MOSAIC has no way to ask."""

        if self._check_availability(endpoint) != KeyCheckAvailability.AVAILABLE:
            return None
        return await self._key_check.check(
            str(endpoint.endpoint),
            value.get_secret_value(),
            model=_messages_models(endpoint)[0],
            now=self._clock(),
        )

    async def _change(
        self,
        endpoint: ModelEndpoint,
        change: Callable[[BedrockKeyRecord], BedrockKeyRecord | None],
        audit: AuditEvent | Callable[[BedrockKeyRecord], AuditEvent | None] | None = None,
    ) -> BedrockKeyRecord:
        """Apply a change to the newest record, again if another one got there first.

        A change that returns None no longer applies, and nothing is saved or audited. It may run
        more than once, so it can't rely on anything read before the record it's given.
        """

        for attempt in range(_SAVE_ATTEMPTS):
            stored = await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
            record = stored or self._blank(endpoint)
            changed = change(record)
            if changed is None:
                return record
            event = audit(record) if callable(audit) else audit
            if stored is None and not await self._endpoints.get_endpoint(
                endpoint.tenant_id, endpoint.id
            ):
                # Removed while MOSAIC was working on it. Its record went with it.
                return changed
            if stored is not None and changed == stored and event is None:
                return stored
            try:
                return await self._save(changed, event)
            except ConflictError:
                if attempt + 1 == _SAVE_ATTEMPTS:
                    raise
                await asyncio.sleep(0)
        raise AssertionError("unreachable")

    async def _save(
        self, record: BedrockKeyRecord, audit: AuditEvent | None
    ) -> BedrockKeyRecord:
        """The only way a record is saved. It replaces the very one it came from, or conflicts."""

        return await self._endpoints.save_bedrock_key(
            record.model_copy(update={
                "updated_at": self._clock(), "revision": record.revision + 1,
            }),
            audit,
        )

    def _blank(self, endpoint: ModelEndpoint) -> BedrockKeyRecord:
        return BedrockKeyRecord(
            id=bedrock_key_id(endpoint.id),
            tenant_id=endpoint.tenant_id,
            endpoint_id=endpoint.id,
            created_at=self._clock(),
        )

    async def _endpoint(self, actor: Actor, endpoint_id: str) -> ModelEndpoint:
        endpoint = await self._endpoints.get_endpoint(actor.tenant_id, endpoint_id)
        if endpoint is None or not endpoint.is_bedrock():
            raise NotFoundError("Bedrock endpoint was not found", details={"id": endpoint_id})
        return endpoint

    async def _secret(self, endpoint: ModelEndpoint) -> KeyVaultSecretId | None:
        if endpoint.credential_reference_id is None:
            return None
        credential = await self._endpoints.get_credential(
            endpoint.tenant_id, endpoint.credential_reference_id
        )
        try:
            return KeyVaultSecretId.parse(str(credential.secret_uri)) if credential else None
        except ValueError:
            return None

    @staticmethod
    def _role(value: str, region: str) -> AwsRole:
        try:
            return AwsRole.parse(value, region=region)
        except ValueError as error:
            raise ValidationError(f"{error}.") from None

    async def _require_free(self, endpoint: ModelEndpoint, role: AwsRole) -> None:
        """One role for one endpoint. ``PricingService`` asks the same before it takes one."""

        if await makes_bedrock_keys(
            self._endpoints, endpoint.tenant_id, role.arn, other_than=endpoint.id
        ):
            raise ConflictError(
                "Another endpoint already uses this AWS role. Create one for this endpoint, "
                "so what each can call stays separate.",
                details={"id": endpoint.id, "reason": "roleInUse"},
            )
        billing = await self._billing_roles(endpoint.tenant_id) if self._billing_roles else set()
        if any(same_role(role.arn, used) for used in billing):
            raise ConflictError(
                "A billing connection already uses this AWS role. Create one for this endpoint.",
                details={"id": endpoint.id, "reason": "roleInUse"},
            )

    def _renewal_switch(
        self, endpoint: ModelEndpoint, record: BedrockKeyRecord
    ) -> RenewalSwitch:
        if endpoint.azure_cloud == "government":
            return RenewalSwitch.GOVERNMENT
        if not endpoint.key_stored_by_mosaic or self._key_store is None:
            return RenewalSwitch.OWN_SECRET
        return RenewalSwitch.ON if record.renews else RenewalSwitch.OFF

    def _require_renewable(self, endpoint: ModelEndpoint) -> None:
        switch = self._renewal_switch(endpoint, self._blank(endpoint))
        if switch == RenewalSwitch.GOVERNMENT:
            raise ConflictError(
                "MOSAIC never holds a key kept in Azure Government, so it can't renew one. Store "
                "each new key in your Key Vault.",
                details={"id": endpoint.id, "reason": str(switch)},
            )
        if switch == RenewalSwitch.OWN_SECRET:
            raise ConflictError(
                "This key is in a Key Vault secret you manage, and MOSAIC doesn't write to it. To "
                "have MOSAIC renew the key, remove the endpoint and register it again by pasting "
                "the key.",
                details={"id": endpoint.id, "reason": str(switch)},
            )

    @staticmethod
    def _check_availability(endpoint: ModelEndpoint) -> KeyCheckAvailability:
        if endpoint.azure_cloud == "government":
            return KeyCheckAvailability.GOVERNMENT
        if not can_check_host(str(endpoint.endpoint)):
            return KeyCheckAvailability.HOST
        if not _messages_models(endpoint):
            return KeyCheckAvailability.NO_MODEL
        return KeyCheckAvailability.AVAILABLE

    def _audit(
        self, actor: Actor, action: str, endpoint: ModelEndpoint,
        details: dict[str, object] | None = None,
    ) -> AuditEvent:
        return AuditEvent(
            id=new_id("audit"),
            tenant_id=endpoint.tenant_id,
            action=action,
            resource_type="modelEndpoint",
            resource_id=endpoint.id,
            actor_object_id=actor.object_id,
            details=details or {},
        )

    async def _gateway_names(self, tenant_id: str) -> dict[str, str]:
        return {item.id: item.name for item in await self._gateways.list_gateways(tenant_id)}

    async def _current_view(self, endpoint: ModelEndpoint) -> BedrockKeyView:
        record = await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
        return self._view(
            endpoint, record or self._blank(endpoint),
            await self._gateway_names(endpoint.tenant_id),
        )

    def _view(
        self, endpoint: ModelEndpoint, record: BedrockKeyRecord, names: dict[str, str]
    ) -> BedrockKeyView:
        now = self._clock()
        stored_at = record.key.stored_at if record.key else None
        switch = self._renewal_switch(endpoint, record)
        others_write = switch in {RenewalSwitch.GOVERNMENT, RenewalSwitch.OWN_SECRET}
        return BedrockKeyView(
            endpoint_id=endpoint.id,
            registered_at=endpoint.created_at,
            recorded_since=record.created_at if record.revision else None,
            revision=record.revision,
            key_serial=record.key_serial,
            status=key_status(record, now, others_write=others_write),
            checked_at=now,
            renewal=switch,
            role_arn=record.role_arn,
            renewal_id=record.setting_id if record.renews else None,
            key=_facts_view(record.key),
            renew_at=renew_at(record.key),
            safe_until=safe_until(record.key),
            gateways=[
                self._gateway_view(item, stored_at, now, names) for item in record.gateways
            ],
            key_check=self._check_availability(endpoint),
            check=record.check,
            failure=record.failure,
            observe_error=record.observe_error,
        )

    def _gateway_view(
        self,
        item: GatewayKeyEvidence,
        stored_at: datetime | None,
        now: datetime,
        names: dict[str, str],
    ) -> GatewayKeyView:
        unseen = gateway_status(item, stored_at, now) == BedrockKeyStatus.NEEDS_LOOK
        return GatewayKeyView(
            gateway_id=item.gateway_id,
            gateway_name=names.get(item.gateway_id, "A removed gateway"),
            requested_at=item.requested_at,
            request_error=item.request_error,
            last_read_at=item.last_read_at,
            read_since_stored=item.read_since(stored_at),
            observe_error=item.observe_error,
            # What was true then may not be now.
            read_error=None if unseen else item.read_error,
            other_secret=item.other_secret and not unseen,
            fixed_version=item.fixed_version and not unseen,
            needs_look=unseen,
            refresh_by=(
                None if item.needs_apply or item.read_since(stored_at)
                else refresh_deadline(item, stored_at)
            ),
            old_key_ends=item.old_key_ends,
        )


@contextmanager
def _no_harm(endpoint: ModelEndpoint) -> Iterator[None]:
    """For a look after a key was stored, which is done whether or not the look works."""

    try:
        yield
    except Exception as error:
        logger.warning(
            "bedrock_key_not_observed", endpoint_id=endpoint.id, error_type=type(error).__name__
        )


def _newer(saved: GatewayKeyEvidence | None, found: GatewayKeyEvidence) -> GatewayKeyEvidence:
    """Of two looks at one gateway about the same key, the one with the later answer."""

    if saved is None or saved.observed_at is None:
        return found
    if found.observed_at is None:
        return saved
    return saved if saved.observed_at > found.observed_at else found


def _ends(facts: BedrockKeyFacts) -> dict[str, object]:
    return {"expiresAt": facts.expires_at.isoformat() if facts.expires_at else None}


def _facts_view(facts: BedrockKeyFacts | None) -> BedrockKeyFactsView | None:
    if facts is None:
        return None
    return BedrockKeyFactsView(
        origin=facts.origin,
        made_at=facts.made_at,
        stored_at=facts.stored_at,
        expires_at=facts.expires_at,
        expiry_source=facts.expiry_source,
    )


def _named_values(
    gateway_id: str, resources: list[PublishedResource]
) -> set[tuple[str, str]]:
    return {
        (gateway_id, item.name) for item in resources
        if item.kind == PublishedResourceKind.NAMED_VALUE
    }


def _messages_models(endpoint: ModelEndpoint) -> list[str]:
    return [
        item.deployment_name for item in endpoint.declared_deployments
        if item.api_shape == ApiShape.ANTHROPIC_MESSAGES
    ]


def _secret_named(value: object) -> KeyVaultSecretId | None:
    try:
        return KeyVaultSecretId.parse(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _azure_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)


def _as_upstream(error: KeyStepError) -> UpstreamError:
    return UpstreamError(
        " ".join(
            part for part in (
                error.message,
                error.remedy,
                # Not that the key in use works. It may have ended, which is why someone tried.
                "Nothing was changed." if error.certain else None,
            ) if part
        ),
        details={"step": str(error.step), "code": error.code},
    )


def trust_policy(identity: MosaicIdentity, account: str, region: str) -> dict[str, object]:
    """Lets MOSAIC's identity in this tenant use the role, and nobody else.

    Both conditions matter. The audience alone would let in any other identity in the tenant that
    can get a token for it.
    """

    provider = identity.issuer.removeprefix("https://")
    return {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {
                "Federated": f"arn:{_partition(region)}:iam::{account}:oidc-provider/{provider}"
            },
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Condition": {"StringEquals": {
                f"{provider}:aud": identity.audience,
                f"{provider}:sub": identity.subject,
            }},
        }],
    }


def permissions_policy(
    endpoint: ModelEndpoint, account: str, region: str, *, reads_list: bool = False
) -> dict[str, object]:
    """The least the role needs: short-term keys, for the declared models, in one region.

    ``reads_list`` adds the two read-only actions for AWS's model list. A key gets its role's
    permissions, so a key made from the role could read it too.

    From AWS's service authorization reference, read 22 December 2026. AWS publishes no worked
    example for ``bedrock-mantle``, so this hasn't been proven against a live account.
    """

    partition = _partition(region)
    models = _messages_models(endpoint)
    list_statement = [LIST_STATEMENT] if reads_list else []
    if can_check_host(str(endpoint.endpoint)):
        return {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": "bedrock-mantle:CallWithBearerToken",
                    "Resource": "*",
                    "Condition": {"StringEquals": {
                        "bedrock-mantle:BearerTokenType": "SHORT_TERM"
                    }},
                },
                {
                    "Effect": "Allow",
                    "Action": ["bedrock-mantle:CreateInference", "bedrock-mantle:CountTokens"],
                    "Resource": f"arn:{partition}:bedrock-mantle:{region}:{account}:project/*",
                    "Condition": {"StringEquals": {"bedrock-mantle:Model": models}},
                },
                *list_statement,
            ],
        }
    resources: list[str] = []
    for model in models:
        prefix, _, regional = model.partition(".anthropic.")
        if regional:
            # A cross-region profile runs the model in any region the profile covers.
            resources += [
                f"arn:{partition}:bedrock:{region}:{account}:inference-profile/{model}",
                f"arn:{partition}:bedrock:*::foundation-model/anthropic.{regional}",
            ]
        else:
            resources.append(f"arn:{partition}:bedrock:{region}::foundation-model/{prefix}")
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": "bedrock:CallWithBearerToken",
                "Resource": "*",
                "Condition": {"StringEquals": {"bedrock:BearerTokenType": "SHORT_TERM"}},
            },
            {
                "Effect": "Allow",
                "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
                "Resource": resources,
            },
            *list_statement,
        ],
    }


def _partition(region: str) -> str:
    return "aws-us-gov" if region.startswith("us-gov-") else "aws"
