"""One proof run at a time on a gateway.

Every script here that writes to a real API Management gateway takes the same marker first: a named
value, ``mosaic-proof-running``, that holds the run's ID. API Management itself refuses to create it
twice, so two runs that start together can't both go on. A run removes its items, and then the
marker, only while the marker holds its own ID. If something it wrote is left, the marker stays too,
so nothing else starts until that run has been cleaned up.

A run that finds the marker gone, or holding something else, has lost the gateway: another run may
have used it. ``RunGuard.lost`` says so, and such a run never passes.

After a run that was cut off, the same script removes what it left, given the run's ID. The run
prints its ID when it starts, and the marker holds it. Two cleanups of the same run aren't kept
apart, so only one may run at a time.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import secrets
import sys
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime

from mosaic_api.domain import ApimResourceId
from mosaic_api.errors import DomainError, UpstreamConflictError
from mosaic_api.integrations.apim import ApimWriter
from mosaic_api.integrations.apim.client import ArmClient

MARKER = "mosaic-proof-running"
UNKNOWN = "unknown"
# How to clean up after each script's run. One of them has no cleanup of its own.
CLEANUPS = {
    "measure_body_size": "verify_pool_body.py --cleanup",
    "verify_pool_body": "verify_pool_body.py --cleanup",
    "verify_compatible_chat": "verify_compatible_chat.py --remove",
    "verify_policy_round_trip": "verify_policy_round_trip.py --remove",
}
ATTEMPTS, WAIT_SECONDS = 4, 15


class GatewayBusy(Exception):
    """Another run holds the gateway, or what holds it can't be told."""


@dataclass(frozen=True)
class Holder:
    """Whose marker is on the gateway, as far as it says."""

    run: str
    what: str
    since: str
    # The version of the marker this was read from.
    etag: str | None = None

    def __str__(self) -> str:
        return f"run {self.run} of {self.what}, started {self.since}"


def new_run() -> str:
    return secrets.token_hex(4)


def run_id(text: str) -> str:
    """The eight characters of a run's ID, as an argument."""

    if not re.fullmatch(r"[0-9a-f]{8}", text):
        raise argparse.ArgumentTypeError("use the eight characters the run printed")
    return text


def is_uncertain(error: DomainError) -> bool:
    """Whether a write may have landed although it failed: Azure gave no answer, or not its own."""

    status = error.details.get("statusCode")
    return not isinstance(status, int) or status >= 500


class RunGuard:
    """The marker, for one run of one script.

    ``also`` names the other scripts whose runs this one can clean up after.
    """

    def __init__(
        self,
        arm: ArmClient,
        resource: ApimResourceId,
        run: str,
        what: str,
        *,
        also: Collection[str] = (),
    ) -> None:
        self._arm, self.run, self.what, self._also = arm, run, what, also
        self._writer = ApimWriter(arm, resource)
        # When this run took the gateway, and whether another may have used it since.
        self.taken = datetime.now(UTC)
        self.lost = False

    async def holder(self) -> Holder | None:
        response = await self._arm.request(
            self._writer.resource_id(f"namedValues/{MARKER}"),
            params=self._writer._params,
            allow_not_found=True,
        )
        if response is None:
            return None
        try:
            value = str((response.json().get("properties") or {}).get("value") or "")
        except (AttributeError, ValueError):
            value = ""
        run, _, rest = value.partition(" ")
        what, _, since = rest.partition(" ")
        etag = response.headers.get("ETag")
        if not re.fullmatch(r"[0-9a-f]{8}", run):
            return Holder(UNKNOWN, "something else", "at an unknown time", etag)
        return Holder(run, what or "an unnamed script", since or "at an unknown time", etag)

    def _is_ours(self, holder: Holder | None) -> bool:
        """Whether the marker is this run's: by its ID, and by the script that wrote it."""

        return (
            holder is not None
            and holder.run == self.run
            and (holder.what == self.what or holder.what in self._also)
        )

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
            # If the answer was lost, the marker says whose it is. A refusal is another run's, even
            # with the same ID. A marker that API Management is still making counts as taken: if it
            # goes away again, this run finds that it lost the gateway.
            holder = await self.holder()
            if holder is None:
                raise GatewayBusy(
                    f"The marker {MARKER} couldn't be made: {type(error).__name__}. Nothing else "
                    f"was changed. If it appears later, clean up after run {self.run}."
                ) from error
            if not is_uncertain(error) or not self._is_ours(holder):
                raise GatewayBusy(self._busy(holder)) from error
            status = 201
        if status != 201:
            raise GatewayBusy(
                f"API Management wrote over the marker {MARKER} instead of refusing to. Another "
                "run may be using this gateway, so check before you remove it."
            )
        self.taken = datetime.now(UTC)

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

        With ``own_names``, this run's items go even if it ``lost`` the gateway, so an empty answer
        doesn't mean that no other run used it.
        """

        self.lost = not await self.is_held_after_all()
        if self.lost and not own_names:
            return [f"everything run {self.run} wrote: the marker {MARKER} doesn't hold its ID"]
        left = await remove()
        if left:
            return left
        # Even a run that couldn't show it held the marker may still have one there to remove.
        if not await self.release():
            return [f"named value {MARKER}"]
        if self.lost and not own_names:
            return [f"not known: run {self.run} lost the marker {MARKER} during the removal"]
        return left

    async def take_over(self) -> None:
        """Hold the gateway to clean up after this run, which was cut off."""

        holder = await self.holder()
        if holder is None:
            await self.take()
        elif not self._is_ours(holder):
            raise GatewayBusy(self._busy(holder))

    async def is_held(self) -> bool:
        """Whether the marker still holds this run's ID, so its items are this run's to remove."""

        return self._is_ours(await self.holder())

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
        """Remove the marker if it's this run's. Returns whether this run's marker is gone.

        The delete names the version that was read, so it can't remove a later run's marker. If the
        marker is another's or gone, this run let it go only if a delete of its own was accepted, or
        its answer was lost. Otherwise it ``lost`` the gateway while it still counted on it.
        """

        let_go = False
        for attempt in range(ATTEMPTS):
            if attempt:
                await asyncio.sleep(WAIT_SECONDS)
            try:
                holder = await self.holder()
                if holder is None or not self._is_ours(holder):
                    self.lost = self.lost or not let_go
                    return True
                if not holder.etag:
                    print("The marker was read without its version, so it stays.", file=sys.stderr)
                    return False
                try:
                    was_there = await self._arm.delete(
                        self._writer.resource_id(f"namedValues/{MARKER}"),
                        params=self._writer._params,
                        if_match=holder.etag,
                        retry=False,
                    )
                except DomainError as error:
                    let_go = let_go or is_uncertain(error)
                    # The marker isn't the version that was just read, so someone changed it.
                    if isinstance(error, UpstreamConflictError) and not let_go:
                        self.lost = True
                    raise
                let_go = let_go or was_there
                if not await self.is_held():
                    self.lost = self.lost or not let_go
                    return True
            except DomainError as error:
                print(f"The marker couldn't be removed: {type(error).__name__}.", file=sys.stderr)
        return False

    def _busy(self, holder: Holder) -> str:
        if holder.run == UNKNOWN:
            return (
                f"This gateway has a marker, {MARKER}, that doesn't say which run it is from. "
                "Nothing was changed. Look at its value in API Management. When you're sure that "
                "none of these scripts is running, delete it there."
            )
        command = CLEANUPS.get(holder.what)
        how = f"{command} {holder.run}" if command else "the same script and its ID"
        return (
            f"This gateway is in use by {holder}. Nothing was changed. If that run is over, clean "
            f"up after it with {how}."
        )
