"""Tags on cost centers, models and MCP servers, for splitting usage and spend. See ADR 0048.

A **static** tag gives a cost center, a model or an MCP server one value, such as
``program=apollo``. MOSAIC adds it when it reports, so the gateway never sees it. A **claim** tag
takes its value from one claim of the caller's validated token, such as ``department``. The gateway
policy reads that claim, bounds it and records it in the attribution trace.

Tags describe calls. Nothing here grants access, chooses a grant or changes a limit, and no tag is
part of a grant's intent.

The definitions are the only list of claims MOSAIC reads: a claim no administrator named here is
never recorded. :func:`recorded_value` is what the compiled policy does to a claim, in Python. Tests
hold the two to the same answer.
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Literal, Protocol, Self

from pydantic import Field, field_validator, model_validator

from mosaic_api.domain import (
    MAX_TAG_VALUE_LENGTH,
    TAG_KEY_PATTERN,
    TAG_VALUE_PATTERN,
    AppliedTag,
    AppliedTagValue,
    EntitlementResource,
    EntitlementResourceKind,
    Entity,
    MosaicModel,
    deterministic_id,
)

MAX_TAGS = 20
MAX_CLAIM_TAGS = 8
MAX_ALLOWED_VALUES = 50
MAX_TAG_USES = 500
MAX_USES = 2000
# What a call records when its claim holds nothing the tag may record.
OTHER_VALUE = "other"
DEFAULT_FALLBACK = "unknown"
CLAIM_PATTERN = r"^[A-Za-z][A-Za-z0-9_.:/-]{0,119}$"

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_UNSAFE = re.compile(r"[^A-Za-z0-9._]+")
_EDGE_DASH = re.compile(r"^-|-$")
_PAIR = re.compile(rf"({TAG_KEY_PATTERN[1:-1]}):({TAG_VALUE_PATTERN[1:-1]})")

# Claims no tag may read: what decides access, what MOSAIC records another way, and what is
# different in every token, so it would never group anything.
REFUSED_CLAIMS = frozenset(
    {
        *("groups", "group", "roles", "role", "scp", "scope", "wids", "hasgroups"),
        *("oid", "objectidentifier", "sub", "nameidentifier"),
        *("aud", "iss", "exp", "nbf", "iat", "nonce", "uti", "jti", "aio", "rh", "sid"),
        *("_claim_names", "_claim_sources", "at_hash", "c_hash"),
    }
)
# Claims known to identify a person, without the separators their names are written with.
PERSONAL_CLAIMS = frozenset(
    {
        *("upn", "userprincipalname", "onpremisesuserprincipalname"),
        *("uniquename", "preferredusername", "loginhint", "windowsaccountname"),
        *("email", "emails", "emailaddress", "mail", "mailnickname", "othermails"),
        *("verifiedprimaryemail", "verifiedsecondaryemail", "proxyaddresses"),
        *("name", "displayname", "givenname", "familyname", "surname"),
        *("samaccountname", "onpremsamaccountname", "onpremisessamaccountname"),
        *("onpremsid", "onpremisessecurityidentifier", "primarysid", "puid", "employeeid"),
        *("ipaddr", "phonenumber", "mobilephone", "telephonenumber", "address", "birthdate"),
    }
)
# How a directory extension's own name is prefixed in a token.
_EXTENSION = re.compile(r"^(?:extn\.|extension_(?:[0-9a-f]{32}_)?)")


def _claim_name(claim: str) -> str:
    """A claim's own name. Older tokens write some as addresses that end with it."""

    return claim.casefold().rstrip("/").rpartition("/")[2]


def is_refused_claim(claim: str) -> bool:
    return _claim_name(claim) in REFUSED_CLAIMS


def is_personal_claim(claim: str) -> bool:
    """Whether a claim is known to identify a person. A custom claim's name may not say so."""

    name = _EXTENSION.sub("", _claim_name(claim))
    return re.sub(r"[_.:-]", "", name) in PERSONAL_CLAIMS


def _same_ignoring_case(text: str) -> str:
    """Text as .NET's ``OrdinalIgnoreCase`` compares it: each character on its own."""

    return "".join(upper if len(upper := letter.upper()) == 1 else letter for letter in text)


def _same_name(label: str) -> str:
    """A tag's name as people tell names apart: not by case, or by how an accent is encoded."""

    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", label).casefold())


# -- what an administrator sets ------------------------------------------------------------------


# A kind of place, the pool a pool model is in, and the place's ID.
Place = tuple[str, str | None, str]
_TAGGED_KINDS = frozenset(
    {
        EntitlementResourceKind.MODEL_API,
        EntitlementResourceKind.POOL_MODEL,
        EntitlementResourceKind.MCP_SERVER,
    }
)


def cost_center_place(cost_center_id: str) -> Place:
    return "costCenter", None, cost_center_id


def resource_place(resource: EntitlementResource) -> Place:
    pooled = resource.kind == EntitlementResourceKind.POOL_MODEL
    return str(resource.kind), resource.scope_id if pooled else None, resource.id


class TagUse(MosaicModel):
    """One cost center, model or MCP server a tag is on, with a static tag's value there."""

    cost_center_id: str | None = Field(default=None, min_length=1, max_length=128)
    # An exact model API, pool model or MCP server, named as grants name it.
    resource: EntitlementResource | None = None
    value: str | None = Field(default=None, pattern=TAG_VALUE_PATTERN)

    @model_validator(mode="after")
    def names_one_place(self) -> Self:
        if (self.cost_center_id is None) == (self.resource is None):
            raise ValueError("A tag is used on one cost center, model or MCP server at a time")
        if self.resource is not None and self.resource.kind not in _TAGGED_KINDS:
            raise ValueError("A tag names an exact model API, pool model or MCP server")
        return self

    @property
    def place(self) -> Place:
        if self.resource is not None:
            return resource_place(self.resource)
        return cost_center_place(self.cost_center_id or "")


class TagAllowedValue(MosaicModel):
    """The text a claim must hold, compared without case, and the value recorded for it."""

    match: str = Field(min_length=1, max_length=64)
    value: str = Field(pattern=TAG_VALUE_PATTERN)

    @field_validator("match")
    @classmethod
    def printable(cls, value: str) -> str:
        if _CONTROL.search(value) or not value.strip():
            raise ValueError("An allowed value must be printable text")
        return value


class TagDefinition(MosaicModel):
    key: str = Field(pattern=TAG_KEY_PATTERN)
    label: str = Field(min_length=1, max_length=80)
    source: Literal["static", "claim"]
    # On every governed call, not only those the uses below name. Claim tags only.
    everywhere: bool = False
    uses: list[TagUse] = Field(default_factory=list, max_length=MAX_TAG_USES)
    # The token claim to read, for a claim tag.
    claim: str | None = Field(default=None, pattern=CLAIM_PATTERN)
    # What a call without exactly one value for the claim records.
    fallback: str = Field(default=DEFAULT_FALLBACK, pattern=TAG_VALUE_PATTERN)
    # How much of a value is kept, when any value is allowed. An application's ID fits whole.
    max_length: int = Field(default=40, ge=1, le=MAX_TAG_VALUE_LENGTH)
    # Empty when any value is allowed, once cleaned.
    values: list[TagAllowedValue] = Field(default_factory=list, max_length=MAX_ALLOWED_VALUES)

    @field_validator("label")
    @classmethod
    def readable(cls, value: str) -> str:
        name = " ".join(value.split())
        if not name or not name.isprintable():
            raise ValueError("A tag's name must be printable text")
        return name

    @model_validator(mode="after")
    def fits_its_source(self) -> Self:
        if len({use.place for use in self.uses}) != len(self.uses):
            raise ValueError(f"The tag {self.key} names each place it's used once")
        if self.source == "static":
            if self.claim is not None or self.values or self.everywhere:
                raise ValueError(f"The static tag {self.key} has a value wherever it's used")
            if any(use.value is None for use in self.uses):
                raise ValueError(f"The static tag {self.key} needs a value wherever it's used")
            return self
        if self.claim is None:
            raise ValueError(f"The tag {self.key} needs the claim its value comes from")
        if is_refused_claim(self.claim):
            raise ValueError(
                f"The claim {self.claim} can't be a tag: it decides access, is recorded another "
                "way, or is different in every token"
            )
        if any(use.value is not None for use in self.uses):
            raise ValueError(f"The tag {self.key} takes its value from the caller's token")
        if len({_same_ignoring_case(item.match) for item in self.values}) != len(self.values):
            raise ValueError(f"The tag {self.key} lists each allowed value once")
        return self

    @property
    def personal(self) -> bool:
        return self.claim is not None and is_personal_claim(self.claim)

    def compiled(
        self, cost_center_codes: Iterable[str] = (), pool_model_ids: Iterable[str] = ()
    ) -> AppliedTag:
        """The tag as a gateway applies it: to calls charged to these cost centers, and to these
        models of a pool, or to every call when neither is given.
        """

        if self.claim is None:
            raise ValueError("A static tag never reaches a gateway")
        return AppliedTag(
            key=self.key,
            claim=self.claim,
            fallback=self.fallback,
            max_length=self.max_length,
            values=[AppliedTagValue(match=item.match, value=item.value) for item in self.values],
            cost_center_codes=sorted({code.casefold() for code in cost_center_codes}),
            pool_model_ids=sorted(set(pool_model_ids)),
            personal=self.personal,
        )


class TagRules(MosaicModel):
    """Every tag, where each is used, and whether claims that identify a person may be read."""

    enabled: bool = True
    personal_claims_allowed: bool = False
    definitions: list[TagDefinition] = Field(default_factory=list, max_length=MAX_TAGS)

    @model_validator(mode="after")
    def fits_together(self) -> Self:
        if len({item.key for item in self.definitions}) != len(self.definitions):
            raise ValueError("Each tag has its own key")
        # Reports, filters and a chargeback's column headers show only the name.
        names: dict[str, str] = {}
        for item in self.definitions:
            name = _same_name(item.label)
            if name in names:
                raise ValueError(f"Two tags are named {names[name]}. Give each its own name")
            names[name] = item.label
        if sum(item.source == "claim" for item in self.definitions) > MAX_CLAIM_TAGS:
            raise ValueError(f"At most {MAX_CLAIM_TAGS} tags can come from the caller's token")
        if sum(len(item.uses) for item in self.definitions) > MAX_USES:
            raise ValueError(f"Tags can be used in at most {MAX_USES} places in all")
        personal = [item.key for item in self.definitions if item.personal]
        if personal and not self.personal_claims_allowed:
            raise ValueError(
                f"{', '.join(personal)} would record who the caller is. Allow claims that identify "
                "a person first"
            )
        return self


class TagSettings(TagRules, Entity):
    """The tenant's tags, in ``desired-state``. Nothing older than them reads the document."""

    entity_type: Literal["tagSettings"] = "tagSettings"


def tag_settings_id(tenant_id: str) -> str:
    return deterministic_id("tagSettings", tenant_id)


def default_tag_settings(tenant_id: str) -> TagSettings:
    return TagSettings(id=tag_settings_id(tenant_id), tenant_id=tenant_id)


# -- what an apply compiles ----------------------------------------------------------------------


class TaggedGrant(Protocol):
    enabled: bool
    cost_center_id: str
    cost_center_code: str


def applied_tags(
    rules: TagRules | None,
    grants: Iterable[TaggedGrant],
    *,
    tokens: bool,
    resource: EntitlementResource | None = None,
    pool_id: str | None = None,
) -> list[AppliedTag]:
    """The claims a publication's policy records, given the grants it enforces.

    ``resource`` is the model API or MCP server it publishes. A pool publishes several models, so it
    gives its ``pool_id`` instead, and its grants name their models.

    Only a tag that can apply to one of its calls is included, so a publication no tag reaches
    keeps the policy it had. One that accepts no ``tokens`` has no claims to read.
    """

    if rules is None or not rules.enabled or not tokens:
        return []
    held = [grant for grant in grants if grant.enabled]
    if not held:
        return []
    codes = {grant.cost_center_id: grant.cost_center_code for grant in held}
    models: set[str] = {grant.pool_model_id for grant in held if hasattr(grant, "pool_model_id")}
    tags: list[AppliedTag] = []
    for item in rules.definitions:
        if item.source != "claim":
            continue
        places = {use.place for use in item.uses}
        if item.everywhere or (resource is not None and resource_place(resource) in places):
            tags.append(item.compiled())
            continue
        charged = [code for id_, code in codes.items() if cost_center_place(id_) in places]
        called = [
            model
            for model in models
            if (str(EntitlementResourceKind.POOL_MODEL), pool_id, model) in places
        ]
        if charged or called:
            tags.append(item.compiled(charged, called))
    return sorted(tags, key=lambda tag: tag.key)


def static_value(
    tag: TagDefinition, *, cost_center_id: str | None, resource: Place | None
) -> str | None:
    """The value a static tag gives calls through one grant, or None where it isn't set.

    When both the cost center and what was called have one, the cost center's counts, because it
    pays.
    """

    values = {use.place: use.value for use in tag.uses}
    charged = values.get(cost_center_place(cost_center_id)) if cost_center_id else None
    return charged or (values.get(resource) if resource is not None else None)


# -- what the gateway records --------------------------------------------------------------------


def recorded_value(tag: AppliedTag, claims: Mapping[str, Sequence[str | None]] | None) -> str:
    """The value a tag records for a token's claims, or for no token. It never fails."""

    found = (claims or {}).get(tag.claim)
    text = found[0] if found is not None and len(found) == 1 else None
    if text is None or not text.strip():
        return tag.fallback
    if tag.values:
        wanted = _same_ignoring_case(text)
        return next(
            (item.value for item in tag.values if _same_ignoring_case(item.match) == wanted),
            OTHER_VALUE,
        )
    kept = _UNSAFE.sub("-", text)[: tag.max_length]
    cleaned = _EDGE_DASH.sub("", kept).lower()
    return cleaned if re.search(r"[a-z0-9]", cleaned) else OTHER_VALUE


def recorded_tags(
    tags: Iterable[AppliedTag],
    claims: Mapping[str, Sequence[str | None]] | None,
    cost_center_code: str,
    pool_model_id: str = "",
) -> str:
    """The trace's ``t=`` value for one call: ``key:value`` pairs joined by commas."""

    code = cost_center_code.casefold()
    return ",".join(
        f"{tag.key}:{recorded_value(tag, claims)}"
        for tag in tags
        if tag.on_every_call
        or code in tag.cost_center_codes
        or pool_model_id in tag.pool_model_ids
    )


def read_tags(text: str) -> dict[str, str]:
    """The pairs a trace's ``t=`` holds, without any that MOSAIC's policy couldn't have written."""

    pairs = (_PAIR.fullmatch(part) for part in text.split(","))
    return {pair[1]: pair[2] for pair in pairs if pair is not None}


# -- API models ----------------------------------------------------------------------------------


class TagSettingsUpdate(TagRules):
    """Replaces every tag, over the revision that was read."""

    revision: str | None = None


class TagPublication(MosaicModel):
    """A published model, pool or MCP server whose gateway should record tags, and whether it does.

    A tag is outside each grant's intent, so grants never show as pending for one. This does.
    """

    kind: Literal["model", "pool", "mcp"]
    id: str
    name: str
    gateway_id: str
    # The tags its policy records now, and those an apply would add, change or stop recording.
    applied_keys: list[str]
    waiting_keys: list[str]


class TagSettingsView(TagRules):
    revision: str | None = None
    # Tags whose claim is known to identify a person.
    personal_keys: list[str] = Field(default_factory=list)
    # What every claim tag adds to one policy at most, and how much it may.
    policy_bytes: int = 0
    policy_limit_bytes: int = 0
    publications: list[TagPublication] = Field(default_factory=list)


class TagPreviewRequest(MosaicModel):
    """A tag, saved or not, and claim text to try it with. Nothing is stored or logged."""

    definition: TagDefinition
    text: str = Field(default="", max_length=2000)


class TagPreview(MosaicModel):
    value: str
    # The claim is one known to identify a person.
    personal: bool = False
