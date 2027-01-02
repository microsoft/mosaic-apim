"""Where a request notice points. Email and Teams share this; the portal's inbox mirrors it.

A link is an address, never authority: the page it opens signs the person in and checks them again.
"""

from urllib.parse import quote

from mosaic_api.model_adoption import ADOPTION_INTEGRATION
from mosaic_api.notifications import NotificationPersona, NotificationSubject

_NAMED_KINDS = {"costCenter", "costCenterMembership", "costCenterChange"}


def request_path(subject: NotificationSubject, persona: NotificationPersona | None) -> str | None:
    """The page for what a notice asks or says about a request or a new model, or None."""

    if subject.integration == ADOPTION_INTEGRATION and persona == "admin":
        if subject.cost_center_id:
            return f"/cost-centers/{quote(subject.cost_center_id, safe='')}?tab=newModels"
        return "/entitlements?tab=newModels"
    if not subject.request_id:
        return None
    request = quote(subject.request_id, safe="")
    if persona == "portal":
        if subject.review_kind is not None:
            return f"/approvals/{subject.review_kind}/{request}"
        if subject.request_kind == "costCenterChange":
            center = quote(subject.cost_center_id or "", safe="")
            return f"/managed-cost-centers/{center}?tab=changes&request={request}"
    kind = (
        f"&requestKind={subject.request_kind}" if subject.request_kind in _NAMED_KINDS else ""
    )
    if persona == "admin":
        return f"/entitlements?tab=requests&selected={request}{kind}"
    return f"/requests?request={request}{kind}"
