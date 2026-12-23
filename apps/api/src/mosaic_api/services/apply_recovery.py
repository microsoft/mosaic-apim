"""What a failed governed apply puts back, and what it says about it (ADR 0011).

Models and pools share these rules. Each service reads and writes its own resources.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from mosaic_api.integrations.apim import ApimClient
from mosaic_api.integrations.apim.writer import ApimWriter
from mosaic_api.services.self_hosted import same_policy

# A failed governed apply's last error starts with this, and then says who can call. It has counts
# and no names, so a notification repeats it.
APPLY_FAILED = "The apply failed"
EARLIER_ACCESS_IN_FORCE = f"{APPLY_FAILED}, and the earlier access is in force."
_API_SETTINGS = (
    "displayName", "description", "path", "subscriptionRequired", "subscriptionKeyParameterNames",
)

# For the run, if storage fails again while recovery looks for keys the run had just issued.
KEYS_NOT_LOOKED_UP = (
    "Keys issued just before the failure couldn't be looked up, so one may still be active."
)

# What callers had when an apply started, as far as MOSAIC could read it.
Standing = Literal["serving", "refusing", "unpublished", "unread"]
WayBack = Literal["putBack", "restrict"]


@dataclass
class Keys:
    """The keys recovery couldn't give the state they should have, by whose they are."""

    problems: list[str] = field(default_factory=list)
    # Keys of grants the plan ends that couldn't be suspended.
    still_work: list[str] = field(default_factory=list)
    # Keys that worked before the apply and couldn't be turned back on.
    not_back: list[str] = field(default_factory=list)
    # Keys that were suspended before the apply, and couldn't be suspended again after it.
    not_off: list[str] = field(default_factory=list)
    # Keys that weren't on the gateway before the apply, and couldn't be confirmed as suspended
    # after it. Their names alone don't show that they were made. By subscription name, because the
    # access in force can have no grant for them.
    new_on: list[str] = field(default_factory=list)
    # All of them by subscription name, because one key can be several grants'.
    unsettled: set[str] = field(default_factory=set)


def ways_back(
    *,
    live: bool,
    ended: bool,
    others: bool,
    same_sign_in: bool,
    callers_left: bool,
    can_restrict: bool,
) -> list[WayBack]:
    """How to get back to serving callers after a failed apply, in the order to try.

    ``putBack`` writes what was live, which is known to work on this gateway. ``restrict`` renders
    the applied access again without the grants the plan ends. That honors a removal, but a
    gateway that refused the new policy may refuse it too. So a plan that removes someone tries
    ``restrict`` first, and any other plan tries ``putBack`` first.

    If the plan also turns off a way to sign in, what was live goes back first, because fewer
    people could call with only what both plans allow. If nobody could, ``can_restrict`` is False
    and ``restrict`` isn't tried: it would stop at a policy that refuses everyone.

    Neither is tried, and every call stays refused, if nothing was serving callers before the
    apply: MOSAIC's record alone never reopens anything. The same goes for a plan that leaves
    nobody able to call (``callers_left``), however it does that, or keeps none of the applied
    grants (``others``): refusing every call then costs nobody access they were meant to keep.
    """

    ways: list[WayBack]
    if not live or not callers_left or (ended and not others):
        ways = []
    elif ended and same_sign_in:
        ways = ["restrict", "putBack"]
    else:
        ways = ["putBack", "restrict"]
    return [way for way in ways if way == "putBack" or can_restrict]


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _unsettled(keys: Keys) -> tuple[str, list[str]]:
    """The keys of grants the plan keeps that aren't as they were: a count, and whose they are."""

    text, names = "", []
    if keys.not_back:
        count = _count(len(keys.not_back), "key")
        text += f" {count} that worked before couldn't be turned back on."
        names.append(f"Keys that couldn't be turned back on: {', '.join(keys.not_back)}.")
    if keys.not_off:
        one = len(keys.not_off) == 1
        text += (
            f" {len(keys.not_off)} key{' that was' if one else 's that were'} suspended before "
            "couldn't be suspended again and may work."
        )
        names.append(f"Keys that couldn't be suspended again: {', '.join(keys.not_off)}.")
    if keys.new_on:
        one = len(keys.new_on) == 1
        text += (
            f" {len(keys.new_on)} key{' that was' if one else 's that were'}n't there before this "
            "apply couldn't be confirmed as suspended and may be active."
        )
        names.append(
            "Not there before this apply, and not confirmed as suspended: "
            f"{', '.join(keys.new_on)}."
        )
    return text, names


def earlier_access(
    noun: str,
    removed: Sequence[str],
    *,
    open_to: str | None,
    tokens: bool,
    keys: Keys | None,
    shared: Sequence[str] = (),
    stopped: Sequence[str] = (),
    unsure: Sequence[str] = (),
) -> tuple[str, list[str]]:
    """What a failed apply that left the earlier access in force must make plain.

    ``removed`` names the grants the plan removes, and ``shared`` those of them whose key also
    serves something its holder keeps, so it had to come back. ``stopped`` names the grants the
    plan keeps whose key had to stay off, because it also serves one of those, and ``unsure`` the
    ones where MOSAIC couldn't confirm the key's state. ``open_to`` says who can call something
    that isn't governed yet. ``keys`` is None when the apply changed
    nothing, so every key is as it was. The sentence has counts only, because a notification
    repeats it. The names are for the run.
    """

    text = (
        f"{EARLIER_ACCESS_IN_FORCE} Nothing this plan adds, changes or removes applies until an "
        "apply succeeds."
    )
    names: list[str] = []
    still_calls = f"Not removed yet, and can still call this {noun}:"
    count = f"{_count(len(removed), 'grant')} this plan removes"
    if open_to is not None:
        text += f" The {noun} isn't governed yet: {open_to}."
    elif removed and keys is None:
        text += f" Until then, {count} can still call this {noun} as before."
        names.append(f"{still_calls} {', '.join(removed)}.")
    elif removed and keys is not None:
        working = len(keys.still_work)
        if tokens:
            text += f" Until then, {count} can still call this {noun} with a Microsoft Entra token."
        if shared:
            text += (
                f" {_count(len(shared), 'grant')} this plan removes can still call it with a key "
                "that also serves a model its holder keeps."
            )
        if working:
            text += (
                f" {_count(working, 'key')} of grants this plan removes couldn't be suspended and "
                "may still work."
            )
        elif shared:
            text += " Any other keys they have stay suspended."
        elif tokens:
            text += " Any keys they have stay suspended."
        else:
            text += f" The keys of {count} stay suspended."
        callers = list(removed) if tokens else [*shared, *keys.still_work]
        if callers:
            names.append(f"{still_calls} {', '.join(callers)}.")
        else:
            names.append(f"Keys kept suspended: {', '.join(removed)}.")
        if working and tokens:
            names.append(f"Keys that couldn't be suspended: {', '.join(keys.still_work)}.")
        if stopped:
            text += (
                f" {_count(len(stopped), 'grant')} this plan keeps can't "
                f"{'use a key' if tokens else f'call this {noun}'} until then either, because of "
                "a key shared with a grant the plan removes."
            )
            names.append(
                f"Kept by this plan, but without {'a key' if tokens else 'access'} until an apply "
                f"succeeds: {', '.join(stopped)}."
            )
        if unsure:
            text += (
                f" {_count(len(unsure), 'grant')} this plan keeps may not be able to "
                f"{'use a key' if tokens else f'call this {noun}'} until then either, because a "
                "key shared with a grant the plan removes couldn't be confirmed as on or off."
            )
            names.append(
                f"Kept by this plan, but maybe without {'a key' if tokens else 'access'} until an "
                f"apply succeeds: {', '.join(unsure)}."
            )
    if keys is not None:
        unsettled, whose = _unsettled(keys)
        text += unsettled
        names.extend(whose)
    return text, names


def restricted_access(keys: Keys) -> tuple[str, list[str]]:
    """What a failed apply says when it serves only the grants its plan keeps."""

    text = (
        f"{APPLY_FAILED}, and only the grants this plan keeps have access. The ones it adds or "
        "removes are refused until an apply succeeds. No keys were rotated."
    )
    unsettled, names = _unsettled(keys)
    return text + unsettled, names


def refused_access(noun: str) -> str:
    return (
        f"{APPLY_FAILED}, and every call to this {noun} is refused until an apply succeeds. No "
        "keys were rotated."
    )


def untouched_access(noun: str, standing: Standing) -> str:
    """What a failed apply that changed nothing says when nothing was known to serve callers."""

    text = f"{APPLY_FAILED} before it changed this {noun}. "
    if standing == "refusing":
        return text + "Every call to it is still refused, as before, until an apply succeeds."
    if standing == "unpublished":
        return text + "It isn't in API Management yet, so nobody can call it."
    return text + "MOSAIC couldn't read who can call it now. That is as it was before."


def open_to(api: dict[str, Any]) -> str:
    """Who can call an API that isn't governed yet, from its live settings."""

    if api.get("subscriptionRequired") is not False:
        return "anyone with its key can call it"
    return "anyone can call it without a key"


def properties(resource: dict[str, Any] | None) -> dict[str, Any]:
    value = (resource or {}).get("properties")
    return value if isinstance(value, dict) else {}


def key_secret(named_value: dict[str, Any] | None) -> str | None:
    """The Key Vault secret a named value reads. It's an identifier, never the key."""

    vault = properties(named_value).get("keyVault")
    value = vault.get("secretIdentifier") if isinstance(vault, dict) else None
    return value if isinstance(value, str) else None


async def require_api_deny(
    client: ApimClient, writer: ApimWriter, api_name: str, deny: str
) -> None:
    """Have the API's own policy refuse every call, not only the fragment.

    Establishing the deny can settle for a fragment that refuses calls. Recovery is about to
    replace the fragment, so that isn't enough there.
    """

    if not same_policy(await client.get_api_policy(api_name), deny):
        await writer.put_api_policy(api_name, deny)


def _template_parameters(operation: dict[str, Any]) -> list[str]:
    return [str(item.get("name")) for item in operation.get("templateParameters") or []]


def _operation(operation: dict[str, Any]) -> tuple[object, ...]:
    """What an operation accepts and how it's described, as MOSAIC writes it."""

    return (
        operation.get("displayName"), operation.get("method"), operation.get("urlTemplate"),
        operation.get("description") or "", _template_parameters(operation),
    )


async def put_back_operations(
    client: ApimClient,
    writer: ApimWriter,
    api_name: str,
    live: dict[str, dict[str, Any]],
    written: Callable[[str, bool], Awaitable[None]],
) -> None:
    """Give each operation the definition it had. ``written`` records one, and if it was gone."""

    for name, operation in live.items():
        found = await client.get_api_operation(api_name, name)
        if found is not None and _operation(properties(found)) == _operation(operation):
            continue
        await writer.put_api_operation(
            api_name,
            name,
            display_name=str(operation.get("displayName") or name),
            method=str(operation.get("method")),
            url_template=str(operation.get("urlTemplate")),
            description=str(operation.get("description") or ""),
            template_parameters=_template_parameters(operation),
        )
        await written(name, found is None)


async def put_back_api(
    client: ApimClient, writer: ApimWriter, name: str, live: dict[str, Any], *, path: str
) -> bool:
    """Give an API the settings it had. Returns whether any had changed."""

    now = properties(await client.get_api(name))
    if all(now.get(setting) == live.get(setting) for setting in _API_SETTINGS):
        return False
    await writer.put_api(
        name,
        display_name=str(live.get("displayName") or name),
        path=str(live.get("path") or path),
        subscription_required=live.get("subscriptionRequired") is not False,
        description=str(live.get("description") or ""),
        subscription_key_names=live.get("subscriptionKeyParameterNames"),
    )
    return True


async def put_back_product(
    client: ApimClient, writer: ApimWriter, name: str, requires_key: bool | None
) -> bool:
    """Give a product the subscription setting it had. Returns whether it had changed."""

    now = properties(await client.get_product(name))
    if requires_key is None or not now or now.get("subscriptionRequired") == requires_key:
        return False
    await writer.put_product(
        name,
        display_name=str(now.get("displayName") or name),
        description=str(now.get("description") or ""),
        subscription_required=requires_key,
    )
    return True
