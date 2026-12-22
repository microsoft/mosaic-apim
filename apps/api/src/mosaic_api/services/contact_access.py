"""Who is a cost-center contact right now. Every contact read, decision and notice asks here."""

from typing import Protocol

from mosaic_api.cost_center_requests import CostCenterRequest
from mosaic_api.cost_centers import CostCenter, PocRole
from mosaic_api.domain import AccessRequestState


class CreationRequests(Protocol):
    async def get_cost_center_request(
        self, tenant_id: str, request_id: str
    ) -> CostCenterRequest | None: ...


def contact_roles(center: CostCenter, object_id: str) -> list[PocRole]:
    return [item.role for item in center.pocs if item.object_id == object_id.casefold()]


async def contacts_active(requests: CreationRequests, center: CostCenter) -> bool:
    """Whether this center's assignments carry authority at all.

    General is never delegated. A center made from a request delegates nothing until that request
    is approved and names this center.
    """

    if center.is_general or not center.etag:
        return False
    if center.poc_creation_request_id is None:
        return True
    origin = await requests.get_cost_center_request(
        center.tenant_id, center.poc_creation_request_id
    )
    return bool(
        origin is not None
        and origin.tenant_id == center.tenant_id
        and origin.state == AccessRequestState.APPROVED
        and origin.cost_center_id == center.id
    )


async def active_contact_ids(
    requests: CreationRequests, center: CostCenter, *, excluding: str | None = None
) -> list[str]:
    """Each current contact once, in assignment order, without the person named."""

    left_out = excluding.casefold() if excluding is not None else None
    found = [
        object_id
        for object_id in dict.fromkeys(item.object_id for item in center.pocs)
        if object_id != left_out
    ]
    return found if found and await contacts_active(requests, center) else []
