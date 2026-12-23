"""One proof run at a time on a gateway.

Every script here that writes to a real API Management gateway takes the same marker first: a named
value, ``mosaic-proof-running``, that holds the run's ID. API Management itself refuses to create it
twice, so two runs that start together can't both go on. A run removes its items, and then the
marker, only while the marker holds its own ID. If something it wrote is left, the marker stays too,
so nothing else starts until that run has been cleaned up.

After a run that was cut off, the same script removes what it left, given the run's ID. The run
prints its ID when it starts, and the marker holds it.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import secrets
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from mosaic_api.domain import ApimResourceId
from mosaic_api.errors import DomainError
from mosaic_api.integrations.apim import ApimClient, ApimWriter
from mosaic_api.integrations.apim.client import ArmClient

MARKER = "mosaic-proof-running"
ATTEMPTS, WAIT_SECONDS = 4, 15


class GatewayBusy(Exception):
    """Another run holds the gateway, or what holds it can't be told."""


@dataclass(frozen=True)
class Holder:
    """Whose marker is on the gateway, as far as it says."""

    run: str
    what: str
    since: str

    def __str__(self) -> str:
        return f"run {self.run} of {self.what}, started {self.since}"


def new_run() -> str:
    return secrets.token_hex(4)


def run_id(text: str) -> str:
    """The eight characters of a run's ID, as an argument."""

    if not re.fullmatch(r"[0-9a-f]{8}", text):
        raise argparse.ArgumentTypeError("use the eight characters the run printed")
    return text


class RunGuard:
    """The marker, for one run of one script."""

    def __init__(self, arm: ArmClient, resource: ApimResourceId, run: str, what: str) -> None:
        self._arm, self.run, self.what = arm, run, what
        self._client, self._writer = ApimClient(arm, resource), ApimWriter(arm, resource)

    async def holder(self) -> Holder | None:
        found = await self._client.get_named_value(MARKER)
        if found is None:
            return None
        value = str((found.get("properties") or {}).get("value") or "")
        run, _, rest = value.partition(" ")
        what, _, since = rest.partition(" ")
        if not re.fullmatch(r"[0-9a-f]{8}", run):
            return Holder("unknown", "something else", "at an unknown time")
        return Holder(run, what or "an unnamed script", since or "at an unknown time")

    async def require_free(self) -> None:
        if (holder := await self.holder()) is not None:
            raise GatewayBusy(self._busy(holder))

    async def take(self) -> None:
        """Take the gateway for this run, or raise without having changed anything.

        The create is sent once. If its answer is lost, the marker says whose it is.
        """

        started = datetime.now(UTC).isoformat(timespec="seconds")
        try:
            status = await self._arm.put_create_status(
                self._writer.resource_id(f"namedValues/{MARKER}"),
                {
                    "properties": {
                        "displayName": MARKER,
                        "value": f"{self.run} {self.what} {started}",
                        "secret": False,
                        "tags": ["mosaic"],
                    }
                },
                params=self._writer._params,
                create_only=True,
            )
        except DomainError as error:
            # Refused because it's there, or the answer was lost. The marker says which.
            holder = await self.holder()
            if holder is None:
                raise GatewayBusy(
                    f"The marker {MARKER} couldn't be made: {type(error).__name__}. Nothing else "
                    f"was changed. If it appears later, clean up after run {self.run}."
                ) from error
            if holder.run != self.run:
                raise GatewayBusy(self._busy(holder)) from error
            return
        if status != 201:
            raise GatewayBusy(
                f"API Management wrote over the marker {MARKER} instead of refusing to. Another "
                "run may be using this gateway, so check before you remove it."
            )

    async def start(self, untouched: Callable[[], Awaitable[None]]) -> None:
        """Take the gateway, then check that nothing of an earlier run is there.

        In that order, so nothing can appear between the check and this run's first write. If the
        check fails, only the marker is removed: what it found isn't this run's.
        """

        await self.take()
        try:
            await untouched()
        except BaseException:
            await self.release()
            raise

    async def finish(
        self, remove: Callable[[], Awaitable[list[str]]], *, own_names: bool = False
    ) -> list[str]:
        """Remove this run's items and then its marker. Returns whatever may still be there.

        Two runs of a script can use the same names, so without ``own_names`` nothing is removed
        unless the marker still holds this run's ID. While anything is left, so is the marker.
        """

        held = await self.is_held_after_all()
        if not held and not own_names:
            return [f"everything run {self.run} wrote: the marker {MARKER} doesn't hold its ID"]
        left = await remove()
        if not left and not await self.release():
            return [f"named value {MARKER}"]
        return left

    async def take_over(self) -> None:
        """Hold the gateway to clean up after this run, which was cut off."""

        holder = await self.holder()
        if holder is None:
            await self.take()
        elif holder.run != self.run:
            raise GatewayBusy(self._busy(holder))

    async def is_held(self) -> bool:
        """Whether the marker still holds this run's ID, so its items are this run's to remove."""

        holder = await self.holder()
        return holder is not None and holder.run == self.run

    async def is_held_after_all(self) -> bool:
        """The same, but a read that fails is tried again: it says nothing either way."""

        for attempt in range(ATTEMPTS):
            if attempt:
                await asyncio.sleep(WAIT_SECONDS)
            try:
                return await self.is_held()
            except DomainError as error:
                print(f"The marker couldn't be read: {type(error).__name__}.", file=sys.stderr)
        return False

    async def release(self) -> bool:
        """Remove the marker if it's this run's. Returns whether this run's marker is gone."""

        for attempt in range(ATTEMPTS):
            if attempt:
                await asyncio.sleep(WAIT_SECONDS)
            try:
                if not await self.is_held():
                    return True
                await self._writer.delete_named_value(MARKER)
                if not await self.is_held():
                    return True
            except DomainError as error:
                print(f"The marker couldn't be removed: {type(error).__name__}.", file=sys.stderr)
        return False

    def _busy(self, holder: Holder) -> str:
        return (
            f"This gateway is in use by {holder}. Nothing was changed. If that run is over, clean "
            "up after it with the same script and its ID."
        )
