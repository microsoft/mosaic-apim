"""Which audience MOSAIC's sign-in to an MCP server may name: that server's own.

An allow rule, so an audience it can't place is refused.
"""

import re
from urllib.parse import urlsplit

from mosaic_api.errors import ValidationError

_APPLICATION = re.compile(r"api://[A-Za-z0-9][A-Za-z0-9._~/-]*")
_WEB = re.compile(r"https://(?P<host>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)(?:/[A-Za-z0-9._~/-]*)?")
# Entra's audience for signing in to another cloud, which has a suffix in some Azure clouds.
_TOKEN_EXCHANGE = "api://azureadtokenexchange"
# Domains that Microsoft's services and many customers' servers share. Being on one doesn't make a
# server part of it, so only its exact address counts there.
_SHARED_DOMAINS = (
    "azure.com", "azure.net", "azure.us", "azure.cn", "azure-api.net", "azure-api.us",
    "azurecontainerapps.io", "azurecontainerapps.us", "azurefd.net", "azurestaticapps.net",
    "azurewebsites.net", "azurewebsites.us", "cloud.microsoft", "cloudapp.net", "microsoft.com",
    "microsoft.us", "trafficmanager.net", "usgovcloudapi.net", "windows.net",
)

_USE_INSTEAD = (
    "Use the audience of the server's own app registration, such as api://<application ID>."
)


def _within(host: str, domain: str) -> bool:
    return host == domain or host.endswith(f".{domain}")


def mcp_audience_reason(server_url: str, audience: str) -> str | None:
    """Why MOSAIC won't sign in to this server with this audience, or None when it will."""

    if _APPLICATION.fullmatch(audience):
        if audience.casefold().startswith(_TOKEN_EXCHANGE):
            return f"This audience isn't an MCP server's own. {_USE_INSTEAD}"
        return None
    match = _WEB.fullmatch(audience)
    if match is None:
        return (
            "MOSAIC can't tell that this audience is the MCP server's own. Use the application ID "
            "URI of the server's app registration, such as api://<application ID>, or an https "
            "address on the server's own domain."
        )
    domain = match["host"].casefold()
    host = (urlsplit(server_url).hostname or "").casefold().rstrip(".")
    shared = any(_within(domain, item) for item in _SHARED_DOMAINS)
    if host == domain or (not shared and _within(host, domain)):
        return None
    return (
        f"This audience is for {domain}, and the MCP server is at {host}. MOSAIC signs in to a "
        f"server only with that server's own audience. {_USE_INSTEAD}"
    )


def require_mcp_audience(server_url: str, audience: str | None) -> None:
    if audience and (reason := mcp_audience_reason(server_url, audience)):
        raise ValidationError(reason, details={"reason": "audienceNotForServer"})
