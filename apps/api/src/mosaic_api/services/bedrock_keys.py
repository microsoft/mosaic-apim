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
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import structlog
from pydantic import SecretStr

from mosaic_api.bedrock_key_lifecycle import (
    RENEW_LEAD,
    RETRY_INTERVAL,
    AwsRoleSetup,
    BedrockKeyFacts,
    BedrockKeyFactsView,
    BedrockKeyRecord,
    BedrockKeyView,
    ExpirySource,
    GatewayKeyEvidence,
    GatewayKeyView,
    KeyCheckAnswer,
    KeyCheckAvailability,
    KeyCheckEvidence,
    KeyFailureStep,
    KeyOrigin,
    RenewalFailure,
    RenewalSwitch,
    gateway_deadline,
    key_status,
    pending_gateways,
    renew_at,
    retry_delay,
    safe_until,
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
from mosaic_api.integrations.key_vault import (
    MANAGED_BY,
    MANAGED_BY_TAG,
    MODEL_ENDPOINT_TAG,
    DatedKeyStore,
)
from mosaic_api.integrations.mcp.credentials import SecretVersion
from mosaic_api.repositories import GatewayRepository, ModelEndpointRepository
from mosaic_api.services.directory import Actor
from mosaic_api.services.model_access import endpoint_mutation_scope, scope_lease

logger = structlog.get_logger()

KEY_SYSTEM_ACTOR = "system:bedrock-key-renewal"
RENEWAL_TAG = "mosaicRenewal"
ROLE_SCOPE = "bedrock-key-roles"
# How often a key nothing is happening to is looked at again, which finds a version an
# administrator stored in Key Vault, and how often a gateway that hasn't read it is asked again.
OBSERVE_INTERVAL = timedelta(minutes=15)
_SAVE_ATTEMPTS = 4
_PARALLEL_ENDPOINTS = 4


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

    # What an administrator sees and does.

    async def list_keys(self, actor: Actor) -> list[BedrockKeyView]:
        records = {
            record.endpoint_id: record
            for record in await self._endpoints.list_bedrock_keys(actor.tenant_id)
        }
        names = await self._gateway_names(actor.tenant_id)
        return [
            self._view(endpoint, records.get(endpoint.id) or self._blank(endpoint), names)
            for endpoint in await self._endpoints.list_endpoints(actor.tenant_id)
            if endpoint.is_bedrock()
        ]

    async def refresh(self, actor: Actor, endpoint_id: str) -> BedrockKeyView:
        """Look at the key in Key Vault, and ask every gateway that hasn't read it to."""

        endpoint = await self._endpoint(actor, endpoint_id)
        await self._observe_key(endpoint)
        await self._observe_gateways(endpoint, ask=True)
        return await self._current_view(endpoint)

    async def key_changed(self, endpoint: ModelEndpoint) -> None:
        """An administrator just stored a key. Never raises: the key is stored either way."""

        try:
            await self._observe_key(endpoint)
            await self._observe_gateways(endpoint, ask=True)
        except Exception as error:
            logger.warning(
                "bedrock_key_not_observed",
                endpoint_id=endpoint.id,
                error_type=type(error).__name__,
            )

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
            if current.key is None or current.key.version != version:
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
        if role_arn:
            account = self._role(role_arn, region).account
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
                permissions_policy(endpoint, account, region), indent=2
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
            made = await self._make(endpoint, role)
            # Again under a lease, so two endpoints can't take one role at the same moment.
            async with scope_lease(self._gateways, actor.tenant_id, ROLE_SCOPE):
                await self._require_free(endpoint, role)
                await self._store(actor, endpoint, made, seen=record.key, turn_on=role)
        except KeyStepError as error:
            raise _as_upstream(error) from None
        await self._observe_gateways(endpoint, ask=True)
        return await self._current_view(endpoint)

    async def turn_off(self, actor: Actor, endpoint_id: str) -> BedrockKeyView:
        """Stop renewing. The current key keeps working until it ends."""

        endpoint = await self._endpoint(actor, endpoint_id)
        await self._change(
            endpoint,
            lambda current: current.model_copy(
                update={"renews": False, "role_arn": None, "renews_since": None, "failure": None}
            ),
            self._audit(actor, "bedrockKey.renewalTurnedOff", endpoint),
        )
        return await self._current_view(endpoint)

    async def renew_now(self, actor: Actor, endpoint_id: str) -> BedrockKeyView:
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
        await self._renew(actor, endpoint, record)
        await self._observe_gateways(endpoint, ask=True)
        return await self._current_view(endpoint)

    # What the background worker does, once a minute.

    async def run_once(self) -> None:
        tenant = self._system.tenant_id
        limit = asyncio.Semaphore(_PARALLEL_ENDPOINTS)

        async def follow(endpoint: ModelEndpoint) -> None:
            async with limit:
                try:
                    await self._follow(endpoint)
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
            if endpoint.is_bedrock()
        ))

    async def _follow(self, endpoint: ModelEndpoint) -> None:
        now = self._clock()
        record = await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
        due = record is not None and self._renewal_due(record, now)
        looked = record.observed_at if record is not None else None
        rechecked = endpoint.access.checked_at
        stale = (
            looked is None
            or now - looked >= OBSERVE_INTERVAL
            or (rechecked is not None and rechecked > looked)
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
            await self._observe_gateways(endpoint)

    @staticmethod
    def _renewal_due(record: BedrockKeyRecord, now: datetime) -> bool:
        if not record.renews or record.role_arn is None:
            return False
        if record.failure is not None:
            return now >= record.failure.next_attempt_at
        # A pasted key that doesn't say when it ends is left alone until someone asks: MOSAIC
        # can't tell that it needs replacing, and it may be there because renewal wasn't working.
        due = renew_at(record.key)
        return due is not None and now >= due

    # Renewing.

    async def _renew(self, actor: Actor, endpoint: ModelEndpoint, record: BedrockKeyRecord) -> None:
        assert record.role_arn is not None
        region = BedrockEndpointUrl.parse(str(endpoint.endpoint)).region
        try:
            made = await self._make(endpoint, AwsRole.parse(record.role_arn, region=region))
            await self._store(actor, endpoint, made, seen=record.key)
        except KeyStepError as error:
            await self._failed(actor, endpoint, error)
        except ConflictError:
            await self._failed(
                actor, endpoint,
                KeyStepError(
                    KeyFailureStep.STORE,
                    "Another change to this endpoint was in progress, so MOSAIC didn't store the "
                    "new key.",
                    code="Busy",
                ),
            )
        except Exception as error:
            await self._failed(
                actor, endpoint,
                KeyStepError(
                    KeyFailureStep.MAKE, "MOSAIC couldn't make a new key.",
                    code=type(error).__name__,
                ),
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
                made_at=now,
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
        *,
        seen: BedrockKeyFacts | None,
        turn_on: AwsRole | None = None,
    ) -> None:
        """Write the key as the secret's next version, unless someone stored another one first."""

        # The same lease as Replace API key and removing the endpoint.
        async with scope_lease(
            self._gateways, endpoint.tenant_id, endpoint_mutation_scope(endpoint.id)
        ):
            current = await self._endpoints.get_endpoint(endpoint.tenant_id, endpoint.id)
            secret = await self._secret(current) if current is not None else None
            if current is None or secret is None or self._key_store is None:
                raise KeyStepError(
                    KeyFailureStep.STORE,
                    "MOSAIC can't reach the Key Vault secret it keeps this endpoint's key in.",
                )
            try:
                newest = await self._facts(current)
            except _Unreadable as error:
                raise KeyStepError(KeyFailureStep.STORE, str(error)) from None
            if seen is not None and seen.version is not None and newest.version != seen.version:
                await self._change(endpoint, lambda record: self._merged(record, newest))
                if turn_on is not None:
                    raise KeyStepError(
                        KeyFailureStep.STORE,
                        "Someone replaced this key while MOSAIC was making one, so MOSAIC kept "
                        "theirs.",
                        remedy="Try again.",
                    )
                return
            tags = {
                MANAGED_BY_TAG: MANAGED_BY,
                MODEL_ENDPOINT_TAG: endpoint.id,
                RENEWAL_TAG: str(made.facts.renewal_id),
            }
            try:
                await self._key_store.put(
                    secret, made.value, tags=tags, expires_at=made.facts.expires_at
                )
            except DomainError as error:
                raise KeyStepError(
                    KeyFailureStep.STORE, str(error), code=type(error).__name__
                ) from None
            stored_at = self._clock()
            facts = made.facts.model_copy(update={"stored_at": stored_at})

            def stored(record: BedrockKeyRecord) -> BedrockKeyRecord:
                changed = self._merged(record, facts).model_copy(
                    update={"check": made.check, "failure": None, "observed_at": stored_at}
                )
                if turn_on is None:
                    return changed
                return changed.model_copy(update={
                    "renews": True, "role_arn": turn_on.arn, "renews_since": stored_at,
                })

            await self._change(
                endpoint, stored,
                self._audit(
                    actor,
                    "bedrockKey.renewalTurnedOn" if turn_on else "bedrockKey.renewed",
                    endpoint,
                    {"expiresAt": facts.expires_at.isoformat() if facts.expires_at else None},
                ),
            )
        # Reads back Key Vault's own version and time, which gateways' reads are compared with.
        await self._observe_key(endpoint)

    async def _failed(
        self, actor: Actor, endpoint: ModelEndpoint, error: KeyStepError
    ) -> None:
        now = self._clock()
        logger.warning(
            "bedrock_key_renewal_failed",
            endpoint_id=endpoint.id, step=str(error.step), code=error.code,
        )

        def failed(record: BedrockKeyRecord) -> BedrockKeyRecord:
            attempts = (record.failure.attempts if record.failure else 0) + 1
            return record.model_copy(update={"failure": RenewalFailure(
                step=error.step,
                code=error.code,
                message=error.message,
                remedy=error.remedy,
                since=record.failure.since if record.failure else now,
                last_attempt_at=now,
                attempts=attempts,
                next_attempt_at=now + retry_delay(attempts),
            )})

        before = await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
        first = before is None or before.failure is None
        await self._change(
            endpoint, failed,
            # The first failure of a run is audited, not every retry.
            self._audit(
                actor, "bedrockKey.renewalFailed", endpoint,
                {"step": str(error.step), "code": error.code},
            ) if first else None,
        )

    # Observing. Nothing here changes a key.

    async def _observe_key(self, endpoint: ModelEndpoint) -> BedrockKeyRecord:
        try:
            facts = await self._facts(endpoint)
        except _Unreadable as error:
            message = str(error)
            return await self._change(endpoint, lambda record: record.model_copy(
                update={"observe_error": message, "observed_at": self._clock()}
            ))
        return await self._change(endpoint, lambda record: self._merged(record, facts))

    def _merged(self, record: BedrockKeyRecord, facts: BedrockKeyFacts) -> BedrockKeyRecord:
        """The record with what the vault holds now. A different version starts its proofs over."""

        now = self._clock()
        seen: dict[str, object] = {"observed_at": now, "observe_error": None}
        known = record.key
        if known is not None and (
            (known.renewal_id is not None and known.renewal_id == facts.renewal_id)
            or (known.version is not None and known.version == facts.version)
        ):
            kept = {
                name: value for name, value in facts.model_dump(by_alias=False).items()
                if value is not None
            }
            return record.model_copy(update={**seen, "key": known.model_copy(update=kept)})
        due = renew_at(facts)
        return record.model_copy(update={
            **seen,
            "key": facts,
            "previous": known,
            "check": None,
            # Someone fixed it by hand, or an earlier attempt did store its key.
            "failure": None if due is None or now < due else record.failure,
            "gateways": [
                item.model_copy(update={"requested_at": None, "request_error": None})
                for item in record.gateways
            ],
        })

    async def _facts(self, endpoint: ModelEndpoint) -> BedrockKeyFacts:
        secret = await self._secret(endpoint)
        if secret is None:
            raise _Unreadable("MOSAIC doesn't know which Key Vault secret holds this key.")
        if endpoint.azure_cloud == "government":
            return await self._government_facts(endpoint, secret)
        try:
            found = await self._read_secret(secret.versionless)
        except UpstreamAuthorizationError:
            raise _Unreadable(
                f"MOSAIC isn't allowed to read the key from Key Vault {secret.vault_name}."
            ) from None
        except ValidationError:
            raise _Unreadable(
                f"The key is missing from Key Vault {secret.vault_name}, or empty."
            ) from None
        except DomainError:
            raise _Unreadable(
                f"MOSAIC couldn't reach Key Vault {secret.vault_name}."
            ) from None
        dates = read_key_dates(found.value.get_secret_value())
        renewal_id = found.tags.get(RENEWAL_TAG)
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

    async def _observe_gateways(self, endpoint: ModelEndpoint, *, ask: bool = False) -> None:
        record = await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
        if record is None or record.key is None:
            return
        key = record.key
        known = {(item.gateway_id, item.named_value): item for item in record.gateways}
        found = await asyncio.gather(*(
            self._gateway_evidence(
                endpoint.tenant_id,
                known.get(binding)
                or GatewayKeyEvidence(gateway_id=binding[0], named_value=binding[1]),
                key,
                ask=ask,
            )
            for binding in sorted((await self._bindings(endpoint.tenant_id))[endpoint.id])
        ))

        def observed(current: BedrockKeyRecord) -> BedrockKeyRecord:
            if current.key is None or current.key.stored_at != key.stored_at:
                return current
            return current.model_copy(update={"gateways": list(found)})

        await self._change(endpoint, observed)

    async def _gateway_evidence(
        self, tenant_id: str, item: GatewayKeyEvidence, key: BedrockKeyFacts, *, ask: bool
    ) -> GatewayKeyEvidence:
        gateway = await self._gateways.get_gateway(tenant_id, item.gateway_id)
        if gateway is None:
            return item
        client = self._client_factory(gateway.arm_resource())
        item = await self._read_named_value(client, item)
        now = self._clock()
        waited = item.requested_at is None or now - item.requested_at >= RETRY_INTERVAL
        if item.read_since(key.stored_at) or not (ask or waited):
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
        return await self._read_named_value(client, asked)

    async def _read_named_value(
        self, client: ApimClient, item: GatewayKeyEvidence
    ) -> GatewayKeyEvidence:
        now = self._clock()
        try:
            found = await client.get_named_value(item.named_value)
        except DomainError:
            return item.model_copy(update={
                "observed_at": now,
                "observe_error": "MOSAIC couldn't read this gateway's settings.",
            })
        properties = (found or {}).get("properties")
        vault = properties.get("keyVault") if isinstance(properties, dict) else None
        last = vault.get("lastStatus") if isinstance(vault, dict) else None
        last = last if isinstance(last, dict) else {}
        code = last.get("code")
        when = _azure_time(last.get("timeStampUtc"))
        update: dict[str, object] = {"observed_at": now, "observe_error": None}
        if isinstance(code, str) and code.strip().casefold() == "success":
            update["read_error"] = None
            if when is not None:
                update["last_read_at"] = when
        elif isinstance(code, str) and code.strip():
            # The code alone. The message beside it can name the secret.
            update["read_error"] = "".join(ch for ch in code if ch.isprintable()).strip()[:80]
        return item.model_copy(update=update)

    async def _bindings(self, tenant_id: str) -> dict[str, set[tuple[str, str]]]:
        """Which gateways read which endpoint's key, from what MOSAIC has applied to them."""

        found: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for publication in await self._gateways.list_publications(tenant_id):
            name = publication.backend_key_name
            if name is not None and _applied(publication.resources, name):
                found[publication.model_endpoint_id].add((publication.gateway_id, name))
        for pool in await self._gateways.list_model_pools(tenant_id):
            for model in pool.models:
                for member in model.members:
                    name = backend_key_name(member.backend_name)
                    if _applied(pool.resources, name):
                        found[member.model_endpoint_id].add((pool.gateway_id, name))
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
        change: Callable[[BedrockKeyRecord], BedrockKeyRecord],
        audit: AuditEvent | None = None,
    ) -> BedrockKeyRecord:
        """Apply a change to the newest record, again if another one got there first."""

        for attempt in range(_SAVE_ATTEMPTS):
            stored = await self._endpoints.get_bedrock_key(endpoint.tenant_id, endpoint.id)
            changed = change(stored or self._blank(endpoint))
            if stored is None and not await self._endpoints.get_endpoint(
                endpoint.tenant_id, endpoint.id
            ):
                # Removed while MOSAIC was working on it. Its record went with it.
                return changed
            if stored is not None and changed == stored and audit is None:
                return stored
            try:
                return await self._endpoints.save_bedrock_key(
                    changed.model_copy(update={"updated_at": self._clock()}), audit
                )
            except ConflictError:
                if attempt + 1 == _SAVE_ATTEMPTS:
                    raise
                await asyncio.sleep(0)
        raise AssertionError("unreachable")

    def _blank(self, endpoint: ModelEndpoint) -> BedrockKeyRecord:
        return BedrockKeyRecord(
            id=bedrock_key_id(endpoint.id),
            tenant_id=endpoint.tenant_id,
            endpoint_id=endpoint.id,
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
        """One role for one endpoint. AWS sees the same MOSAIC identity for all of them."""

        for record in await self._endpoints.list_bedrock_keys(endpoint.tenant_id):
            if record.endpoint_id != endpoint.id and record.role_arn == role.arn:
                raise ConflictError(
                    "Another endpoint already uses this AWS role. Create one for this endpoint, "
                    "so what each can call stays separate.",
                    details={"id": endpoint.id, "reason": "roleInUse"},
                )
        if self._billing_roles and role.arn in await self._billing_roles(endpoint.tenant_id):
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
        return BedrockKeyView(
            endpoint_id=endpoint.id,
            status=key_status(record, now),
            checked_at=now,
            renewal=self._renewal_switch(endpoint, record),
            role_arn=record.role_arn,
            key=_facts_view(record.key),
            previous=_facts_view(record.previous),
            renew_at=renew_at(record.key),
            safe_until=safe_until(record.key),
            gateway_by=gateway_deadline(record),
            gateways=[
                GatewayKeyView(
                    gateway_id=item.gateway_id,
                    gateway_name=names.get(item.gateway_id, "A removed gateway"),
                    requested_at=item.requested_at,
                    request_error=item.request_error,
                    last_read_at=item.last_read_at,
                    read_since_stored=item.read_since(stored_at),
                    read_error=item.read_error,
                    observe_error=item.observe_error,
                )
                for item in record.gateways
            ],
            key_check=self._check_availability(endpoint),
            check=record.check,
            failure=record.failure,
            observe_error=record.observe_error,
        )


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


def _applied(resources: list[PublishedResource], name: str) -> bool:
    return any(
        item.kind == PublishedResourceKind.NAMED_VALUE and item.name == name for item in resources
    )


def _messages_models(endpoint: ModelEndpoint) -> list[str]:
    return [
        item.deployment_name for item in endpoint.declared_deployments
        if item.api_shape == ApiShape.ANTHROPIC_MESSAGES
    ]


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
                error.message, error.remedy, "Nothing was changed, and the key in use still works."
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
    endpoint: ModelEndpoint, account: str, region: str
) -> dict[str, object]:
    """The least the role needs: short-term keys, for the declared models, in one region.

    From AWS's service authorization reference, read 22 December 2026. AWS publishes no worked
    example for ``bedrock-mantle``, so this hasn't been proven against a live account.
    """

    partition = _partition(region)
    models = _messages_models(endpoint)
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
        ],
    }


def _partition(region: str) -> str:
    return "aws-us-gov" if region.startswith("us-gov-") else "aws"
