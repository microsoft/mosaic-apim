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

import httpx
from mosaic_api.domain import ApimResourceId
from mosaic_api.errors import DomainError, UpstreamAuthorizationError, UpstreamConflictError
from mosaic_api.integrations.apim import ApimWriter
from mosaic_api.integrations.apim.client import ArmClient

MARKER = "mosaic-proof-running"
UNKNOWN = "unknown"
# How to clean up after each script's run. One of them has no cleanup of its own.
CLEANUPS = {
    "measure_body_size": "verify_pool_body.py --cleanup",
    "verify_pool_body": "verify_pool_body.py --cleanup",
    "verify_compatible_chat": "verify_compatible_chat.py --remove",
    "verify_keyless_sign_in": "verify_keyless_sign_in.py --remove",
    "verify_policy_round_trip": "verify_policy_round_trip.py --remove",
    "verify_deleted_gateway": "verify_deleted_gateway.py --remove",
    "verify_bedrock_request": "verify_bedrock_request.py --cleanup",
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
    if isinstance(status, int):
        return status >= 500
    # Without a token or a connection, nothing was sent.
    unsent = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
    return not isinstance(error, UpstreamAuthorizationError) and not isinstance(
        error.__cause__, unsent
    )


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
            status = await self._arm.write_once(
                "PUT",
                self._writer.resource_id(f"namedValues/{MARKER}"),
                json={
                    "properties": {
                        "displayName": MARKER,
                        "value": f"{self.run} {self.what} {started}",
                        "secret": False,
                        "tags": ["mosaic"],
                    }
                },
                params=self._writer._params,
                if_none_match="*",
            )
        except DomainError as error:
            # A refusal is another run's marker, even with the same ID.
            if not is_uncertain(error):
                holder = await self.holder()
                raise GatewayBusy(
                    self._busy(holder) if holder else self._not_made(type(error).__name__)
                ) from error
            why = type(error).__name__
        else:
            if status == 200:
                raise GatewayBusy(
                    f"API Management wrote over the marker {MARKER} instead of refusing to. "
                    "Another run may be using this gateway, so check before you remove it."
                )
            why = "it was accepted, but couldn't be read back"
        # Whether the create was accepted or its answer was lost, the marker says whose it is. If
        # it goes away again later, this run finds that it lost the gateway.
        for attempt in range(ATTEMPTS):
            if attempt:
                await asyncio.sleep(WAIT_SECONDS)
            try:
                holder = await self.holder()
            except DomainError as error:
                print(f"The marker couldn't be read: {type(error).__name__}.", file=sys.stderr)
                continue
            if self._is_ours(holder):
                self.taken = datetime.now(UTC)
                return
            if holder is not None:
                raise GatewayBusy(self._busy(holder))
        raise GatewayBusy(self._not_made(why))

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

        # A loss that was already found stays one, even if the marker can be read again.
        self.lost = not await self.is_held_after_all() or self.lost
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

        The delete names the version that was read first, so it can't remove a later run's marker,
        and any success means that this version is gone. After that, or once it was refused because
        the marker had changed, this only looks. If the marker is another's or gone, this run let it
        go only if a delete of its own was accepted, or its answer was lost. Otherwise it ``lost``
        the gateway while it still counted on it.
        """

        let_go = settled = False
        version: str | None = None
        for attempt in range(ATTEMPTS):
            if attempt:
                await asyncio.sleep(WAIT_SECONDS)
            try:
                holder = await self.holder()
                if holder is None or not self._is_ours(holder):
                    self.lost = self.lost or not let_go
                    return True
                if settled:
                    continue
                if not holder.etag:
                    print("The marker was read without its version, so it stays.", file=sys.stderr)
                    return False
                version = version or holder.etag
                try:
                    status = await self._arm.write_once(
                        "DELETE",
                        self._writer.resource_id(f"namedValues/{MARKER}"),
                        params=self._writer._params,
                        if_match=version,
                    )
                except DomainError as error:
                    let_go = let_go or is_uncertain(error)
                    # The marker isn't the version that was read, so someone changed it.
                    if isinstance(error, UpstreamConflictError):
                        settled, self.lost = True, self.lost or not let_go
                    raise
                if status is not None:
                    let_go = settled = True
                    print(f"The marker's delete was answered {status}.", file=sys.stderr)
                if not await self.is_held():
                    self.lost = self.lost or not let_go
                    return True
            except DomainError as error:
                print(f"The marker couldn't be removed: {type(error).__name__}.", file=sys.stderr)
        return False

    def _not_made(self, why: str) -> str:
        return (
            f"The marker {MARKER} couldn't be made: {why}. Nothing else was changed. If it's there "
            f"or appears later, clean up after run {self.run}."
        )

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
