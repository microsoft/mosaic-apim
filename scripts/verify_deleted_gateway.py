"""Check what API Management answers about a self-hosted gateway that was deleted.

To unpublish from a gateway that's gone, MOSAIC reads and removes that gateway's link to an API
(ADR 0053). If the gateway was deleted from API Management too, that works only if API Management
answers that the link isn't there, instead of with an error. This adds a throwaway gateway and API,
links them, deletes the gateway, and makes it again to see whether the link comes back. Then it
deletes the gateway once more and does what MOSAIC would.

No model or API is called, and nothing runs anywhere: the gateway is only an entry in API
Management. The API has no operations and no address behind it. Both are named
``mosaic-proof-deleted-gateway``. The script refuses to start if one of them exists, or while
another proof run holds the service (``proof_guard.py``), and removes both when it ends. If it's
killed before then, run it again with ``--remove`` and the ID it printed.

The report holds results only, with no address and no tenant or resource ID. See "A self-hosted
gateway that was deleted" in docs/verification.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from azure.identity.aio import AzureCliCredential
from mosaic_api.domain import ApimResourceId
from mosaic_api.errors import DomainError
from mosaic_api.integrations.apim import ApimClient, ApimWriter
from mosaic_api.integrations.apim.client import ArmClient

try:
    from scripts.proof_guard import GatewayBusy, RunGuard, new_run, run_id
except ModuleNotFoundError:  # Run as a file, the scripts folder itself is on the path.
    from proof_guard import GatewayBusy, RunGuard, new_run, run_id  # type: ignore[no-redef]

NAME = "mosaic-proof-deleted-gateway"
CHECKS = ("linkGone", "apiStays", "madeAgainIsEmpty", "removalAccepted")
REMOVAL_ROUNDS = 4
REMOVAL_WAIT_SECONDS = 15


class ProofFailed(Exception):
    """API Management did something other than what MOSAIC relies on."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ProofFailed(message)


class Fixture:
    """The throwaway gateway and API, and their removal."""

    def __init__(self, arm: ArmClient, resource: ApimResourceId) -> None:
        self.arm = arm
        self.client, self.writer = ApimClient(arm, resource), ApimWriter(arm, resource)
        self.gateway = self.writer.resource_id(f"gateways/{NAME}")

    async def existing(self) -> list[str]:
        gateway, api = await asyncio.gather(
            self.client.get_self_hosted_gateway(NAME), self.client.get_api(NAME)
        )
        found = {f"self-hosted gateway {NAME}": gateway, f"API {NAME}": api}
        return [label for label, live in found.items() if live is not None]

    async def require_untouched(self) -> None:
        found = await self.existing()
        require(not found, f"Already there: {', '.join(found)}. Nothing was changed.")

    async def add_gateway(self) -> None:
        await self.arm.put(
            self.gateway,
            {
                "properties": {
                    "description": "Temporary. Removed when the check ends.",
                    "locationData": {"name": "Temporary proof"},
                }
            },
            params=self.writer._params,
        )

    async def delete_gateway(self) -> None:
        await self.writer._delete(f"gateways/{NAME}")

    async def add_linked_api(self) -> None:
        await self.writer.put_api(
            NAME,
            display_name=NAME,
            path=NAME,
            subscription_required=True,
            description="Temporary. Removed when the check ends.",
            use_default_subscription_key_names=True,
        )
        await self.writer.attach_gateway_api(NAME, NAME)
        require(await self.is_linked(), "The gateway wasn't linked, so this shows nothing.")

    async def is_linked(self) -> bool:
        return await self.client.get_gateway_api(NAME, NAME) is not None

    async def remove(self) -> list[str]:
        """Delete both by exact name. Returns whatever may still be there."""

        left = ["not known: the service couldn't be read"]
        for attempt in range(REMOVAL_ROUNDS):
            if attempt:
                await asyncio.sleep(REMOVAL_WAIT_SECONDS)
            for delete in (self.delete_gateway, lambda: self.writer.delete_api(NAME)):
                try:
                    await delete()
                except DomainError as error:
                    print(f"Removal problem: {error.message}", file=sys.stderr)
            try:
                left = await self.existing()
            except DomainError as error:
                print(f"Removal problem: {error.message}", file=sys.stderr)
                continue
            if not left:
                return []
        return left


async def measure(fixture: Fixture) -> dict[str, str]:
    """Each check's result. One that got no usable answer is an error, which is what MOSAIC gets."""

    await fixture.add_gateway()
    await fixture.add_linked_api()
    await fixture.delete_gateway()

    async def link_gone() -> str:
        require(not await fixture.is_linked(), "The link is still listed.")
        return "MOSAIC reads that there's no link."

    async def api_stays() -> str:
        live = await fixture.client.get_api(NAME)
        require(live is not None, "The API went with the gateway.")
        return "The API is still there, for MOSAIC to remove."

    async def made_again_is_empty() -> str:
        await fixture.add_gateway()
        require(not await fixture.is_linked(), "The new gateway has the old one's link.")
        return "A new gateway with the same name has no link to the API."

    async def removal_accepted() -> str:
        # Last, because it would clear a link that the service kept and the check above looks for.
        await fixture.delete_gateway()
        removed = await fixture.writer.detach_gateway_api(NAME, NAME)
        return f"It answered that the link {'was removed' if removed else 'was already gone'}."

    actions: tuple[Callable[[], Awaitable[str]], ...] = (
        link_gone, api_stays, made_again_is_empty, removal_accepted,
    )
    results: dict[str, str] = {}
    for check, action in zip(CHECKS, actions, strict=True):
        try:
            detail, results[check] = await action(), "confirmed"
        except ProofFailed as error:
            detail, results[check] = str(error), "failed"
        except DomainError as error:
            # Azure's reason can name resources, so it's for the person running this only.
            print(f"Azure said: {error.message}", file=sys.stderr)
            detail, results[check] = type(error).__name__, "error"
        print(f"{results[check]:>9}  {check}: {detail}", flush=True)
    return results


def write_report(path: Path, content: dict[str, object]) -> None:
    path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


async def check(arm: ArmClient, args: argparse.Namespace) -> int:
    resource = ApimResourceId.parse(args.gateway)
    fixture = Fixture(arm, resource)
    guard = RunGuard(arm, resource, args.remove or new_run(), "verify_deleted_gateway")
    if args.remove:
        await guard.take_over()
        left = await guard.finish(fixture.remove)
        print(f"May still be there: {', '.join(left)}" if left else "None of it is there.")
        return 1 if left else 0
    sku = ((await fixture.client.get_service() or {}).get("sku") or {}).get("name")
    require(sku == "Developer", "Use a service on the Developer tier. Nothing was changed.")
    await guard.require_free()
    await fixture.require_untouched()
    if not args.run:
        print("Ready. The service has none of this script's resources. Nothing was changed.")
        return 0
    print(f"This is run {guard.run}. If it's cut off, use --remove {guard.run}.", flush=True)
    await guard.start(fixture.require_untouched)
    started, results = datetime.now(UTC), dict.fromkeys(CHECKS, "notRun")
    left = ["not known: the removal didn't finish"]
    try:
        results |= await measure(fixture)
    finally:
        left = await guard.finish(fixture.remove)
        print(f"May still be there: {', '.join(left)}" if left else "Everything it wrote is gone.")
    if args.report:
        write_report(
            Path(args.report),
            {
                "startedAt": started.isoformat(timespec="seconds"),
                "gatewaySku": sku,
                "checks": results,
                "removed": not left,
            },
        )
    print(json.dumps(results))
    return 0 if not left and set(results.values()) == {"confirmed"} else 1


async def run(args: argparse.Namespace) -> int:
    async with AzureCliCredential() as credential, ArmClient(credential) as arm:
        return await check(arm, args)


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--gateway", required=True, help="API Management resource ID")
    parser.add_argument("--report", help="Write the results to this JSON file")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--run", action="store_true", help="Write to the service. Without it, only read"
    )
    action.add_argument(
        "--remove", type=run_id, metavar="RUN", help="Only delete what the killed run RUN left"
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(run(parse())))
    except (ProofFailed, GatewayBusy, DomainError) as error:
        sys.exit(str(error))
