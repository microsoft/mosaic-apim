"""How a compiled policy reads the caller's tags. See ADR 0048.

One ``set-variable`` puts every tag that applies to a call in ``mosaic-tags``, as ``key:value``
pairs joined by commas. It runs after the call's grant is settled, just before the attribution
trace, and only that trace and its Application Insights property read it. No lookup, counter, limit
or refusal does, so a claim can describe a call and never decide one.

An expression that throws ends the call with a 500, so this one catches everything. The call then
goes on and records no tag, which reports count as not recorded. It doesn't record the fallback,
because that says something about the caller's token.

:func:`mosaic_api.tags.recorded_tags` is the same decision in Python.
"""

import json
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence

from mosaic_api.domain import AppliedTag
from mosaic_api.errors import ValidationError
from mosaic_api.integrations.policy_text import _expression, _literal, _variable
from mosaic_api.tags import OTHER_VALUE

TAGS_VARIABLE = "mosaic-tags"
TAGS = f'(string)context.Variables["{TAGS_VARIABLE}"]'
# The trace's key for them, and the Application Insights property that repeats it.
TAG_TRACE_KEY = ("t", TAGS, TAGS_VARIABLE)
# How much of a fragment tags may take. A fragment may be 512 KB, and its grants need the room.
MAX_TAG_BYTES = 32 * 1024
_REGEX = "System.Text.RegularExpressions.Regex"


def _tag_lines(tag: AppliedTag, index: int) -> list[str]:
    """One tag's statements. Each access is checked first, so a token can't make one throw."""

    claim, value = f"c{index}", f"v{index}"
    name = _literal(tag.claim)
    fallback, other = _literal(tag.fallback), _literal(OTHER_VALUE)
    lines = [
        f"var {claim} = claims == null || !claims.ContainsKey({name}) ? null : claims[{name}];",
        f"var {value} = {claim} == null || {claim}.Length != 1"
        f' || String.IsNullOrWhiteSpace({claim}[0]) ? "" : {claim}[0];',
    ]
    if tag.values:
        # Only what the administrator wrote is ever recorded, never the claim's own text.
        chosen = "".join(
            f"String.Equals({value}, {_literal(item.match)}, StringComparison.OrdinalIgnoreCase)"
            f" ? {_literal(item.value)} : "
            for item in tag.values
        )
        lines.append(f'{value} = {value} == "" ? {fallback} : {chosen}{other};')
    else:
        # Cleaned before it's lowercased, so only ASCII letters ever change case. A run of unsafe
        # characters becomes one dash, which keeps both patterns linear in the claim's length.
        lines += [
            f'if ({value} == "") {{',
            f"{value} = {fallback};",
            "} else {",
            f'{value} = {_REGEX}.Replace({value}, "[^A-Za-z0-9._]+", "-");',
            f"{value} = {value}.Length > {tag.max_length}"
            f" ? {value}.Substring(0, {tag.max_length}) : {value};",
            f'{value} = {_REGEX}.Replace({value}, "^-|-$", "").ToLowerInvariant();',
            f'{value} = {_REGEX}.IsMatch({value}, "[a-z0-9]") ? {value} : {other};',
            "}",
        ]
    lines.append(f"tags = tags + {_literal(f',{tag.key}:')} + {value};")
    if tag.on_every_call:
        return lines
    applies = [f"center == {_literal(code)}" for code in tag.cost_center_codes]
    applies += [f"model == {_literal(model)}" for model in tag.pool_model_ids]
    return [f"if ({' || '.join(applies)}) {{", *lines, "}"]


def _tags_expression(tags: Sequence[AppliedTag]) -> str:
    lines = [
        "try {",
        'var jwt = context.Variables.ContainsKey("mosaic-validated-token")'
        ' ? context.Variables["mosaic-validated-token"] as Jwt : null;',
        "var claims = jwt == null ? null : jwt.Claims;",
        'var tags = "";',
    ]
    if any(tag.cost_center_codes for tag in tags):
        lines.append('var center = (string)context.Variables["mosaic-cost-center"];')
    if any(tag.pool_model_ids for tag in tags):
        # The pool model the call was matched to, which a pool's policy sets before its grant.
        lines.append(
            'var model = context.Variables.GetValueOrDefault<string>("mosaic-pool-model-id", "");'
        )
    for index, tag in enumerate(tags):
        lines += _tag_lines(tag, index)
    return _expression(
        [*lines, 'return tags == "" ? "" : tags.Substring(1);', '} catch { return ""; }']
    )


def tag_policy_bytes(tags: Sequence[AppliedTag]) -> int:
    """What these tags add to a fragment, in bytes, apart from the trace's own few."""

    if not tags:
        return 0
    parent = ET.Element("fragment")
    _variable(parent, TAGS_VARIABLE, _tags_expression(tags))
    return len(ET.tostring(parent[0], encoding="utf-8"))


def append_tags(parent: ET.Element, tags: Sequence[AppliedTag]) -> list[tuple[str, str, str]]:
    """Read the call's tags, and return the trace key that records them. Nothing for no tags."""

    if not tags:
        return []
    size = tag_policy_bytes(tags)
    if size > MAX_TAG_BYTES:
        raise ValidationError(
            f"These tags would add {size:,} bytes to the policy; the most they may add is "
            f"{MAX_TAG_BYTES:,}. Use fewer allowed values or places.",
            details={"reason": "tagsTooLarge", "bytes": size, "limit": MAX_TAG_BYTES},
        )
    _variable(parent, TAGS_VARIABLE, _tags_expression(tags))
    return [TAG_TRACE_KEY]


def describe_tags(tags: Sequence[AppliedTag]) -> list[str]:
    """What the gateway records about a caller, for a policy's description and its review."""

    return [f"Tag {tag.key}: {describe_tag(tag)}" for tag in tags]


def describe_allowed_values(tag: AppliedTag) -> str:
    """What each claim value is recorded as, for the review: sending one elsewhere is a change.

    Quoted as JSON, so text with a quote or a separator in it can't read as another mapping.
    """

    claims: dict[str, list[str]] = {}
    for item in tag.values:
        claims.setdefault(item.value, []).append(json.dumps(item.match, ensure_ascii=False))
    return "; ".join(
        f"{value} for {' or '.join(sorted(matches))}" for value, matches in sorted(claims.items())
    )


def describe_tag(tag: AppliedTag, models: Mapping[str, str] | None = None) -> str:
    """One tag in words. ``models`` names a pool's models by ID, where the reader has the pool."""

    parts = [f"records the caller's {tag.claim} claim"]
    if tag.personal:
        parts.append("which identifies a person")
    if tag.values:
        allowed = ", ".join(sorted({item.value for item in tag.values}))
        parts.append(f"as one of {allowed}, or {OTHER_VALUE}")
    else:
        parts.append(f"cleaned and cut to {tag.max_length} characters")
    parts.append(f"or {tag.fallback} when the token has none")
    reached = []
    if tag.cost_center_codes:
        reached.append(f"for calls charged to {', '.join(tag.cost_center_codes)}")
    if tag.pool_model_ids and models is not None:
        names = sorted(models.get(model, model) for model in tag.pool_model_ids)
        reached.append(f"for calls to {', '.join(names)}")
    elif count := len(tag.pool_model_ids):
        reached.append(f"for calls to {count} of the pool's models")
    parts.append(" and ".join(reached) or "for every call")
    return "; ".join(parts)
