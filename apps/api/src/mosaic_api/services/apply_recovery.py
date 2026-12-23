"""What a failed governed apply puts back, and what it says about it (ADR 0011).

Models and pools share these rules. Each service reads and writes its own resources.
"""

from collections.abc import Sequence
from typing import Any, Literal

from mosaic_api.integrations.apim import ApimClient
from mosaic_api.integrations.apim.writer import ApimWriter

# How a failed apply's run says that it took nothing from anyone. Notifications look for it.
EARLIER_ACCESS_IN_FORCE = "The apply failed, and the earlier access is in force."
_API_SETTINGS = (
    "displayName", "description", "path", "subscriptionRequired", "subscriptionKeyParameterNames",
)

WayBack = Literal["putBack", "restrict"]


def ways_back(
    *, live: bool, ended: bool, others: bool, same_sign_in: bool, can_restrict: bool = True
) -> list[WayBack]:
    """How to get back to serving callers after a failed apply, in the order to try.

    ``putBack`` writes what was live, which is known to work on this gateway. ``restrict`` renders
    the applied access again without the grants the plan ends. That honors a removal, but a
    gateway that refused the new policy may refuse it too. So a plan that removes someone tries
    ``restrict`` first, and any other plan tries ``putBack`` first.

    If nobody else is left to serve, what was live never goes back: refusing every call then costs
    nobody access they were meant to keep. If the plan also changes how people sign in, it goes
    back first, because what both plans allow could be nothing.
    """

    ways: list[WayBack]
    if not live or (ended and not others):
        ways = ["restrict"]
    elif ended and same_sign_in:
        ways = ["restrict", "putBack"]
    else:
        ways = ["putBack", "restrict"]
    return [way for way in ways if way == "putBack" or can_restrict]


def earlier_access(
    noun: str, removed: Sequence[str], *, governed: bool, reach: str | None
) -> tuple[str, list[str]]:
    """What a failed apply that left the earlier access in force must make plain.

    ``removed`` names the grants the plan removes, and ``reach`` says how they can still call, or
    is None if they can't. The sentence has counts only, because a notification repeats it. The
    names are for the run.
    """

    text = (
        f"{EARLIER_ACCESS_IN_FORCE} Nothing this plan adds, changes or removes applies until an "
        "apply succeeds."
    )
    if not governed:
        return f"{text} The {noun} isn't governed yet: anyone with its key can call it.", []
    if not removed:
        return text, []
    count = f"{len(removed)} grant{'' if len(removed) == 1 else 's'} this plan removes"
    names = ", ".join(removed)
    if reach is None:
        return f"{text} The keys of {count} stay suspended.", [f"Keys kept suspended: {names}."]
    return (
        f"{text} Until then, {count} can still call this {noun} {reach}",
        [f"Not removed yet, and can still call this {noun}: {names}."],
    )


def properties(resource: dict[str, Any] | None) -> dict[str, Any]:
    value = (resource or {}).get("properties")
    return value if isinstance(value, dict) else {}


def key_secret(named_value: dict[str, Any] | None) -> str | None:
    """The Key Vault secret a named value reads. It's an identifier, never the key."""

    vault = properties(named_value).get("keyVault")
    value = vault.get("secretIdentifier") if isinstance(vault, dict) else None
    return value if isinstance(value, str) else None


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
