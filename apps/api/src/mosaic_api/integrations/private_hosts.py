"""Addresses of model servers inside a customer's own network.

:func:`mosaic_api.integrations.generative_protocols.admit_custom_chat_url` accepts only public
hosts, and nothing here loosens it. This is a second, separate rule for a server an administrator
approves for one self-hosted gateway: an exact host and port, never a pattern or a range. The
decision record is ``docs/adr/0047-self-hosted-model-servers.md``.

An address is read as text and accepted only in its one plain spelling, because URL parsers
disagree about the others: some read ``0x7f.1`` or ``2130706433`` as loopback. Names are never
resolved. MOSAIC can't see the customer's DNS, so what it found would say nothing about what the
gateway will find, and the review says that instead. For the same reason, the gateway's machine and
the Kubernetes API are refused only by the names and addresses they always have. Their private
addresses look like any other, and only the gateway's outbound rules can keep it from those.
"""

import ipaddress
import re
from dataclasses import dataclass

from mosaic_api.integrations.generative_protocols import (
    BASE_PATH_SEGMENT,
    MAX_BASE_PATH_SEGMENTS,
)

_URL = re.compile(
    r"(?i:https)://"
    r"(?P<host>\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)"
    r"(?P<port>:[1-9][0-9]{0,4})?"
    r"(?P<path>/[A-Za-z0-9._/-]*)?",
    re.ASCII,
)
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
# What browsers and most HTTP clients read as an IPv4 address in some notation, whatever it's worth.
_NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*", re.ASCII)
# A lookahead, so overlapping addresses such as the second in ``10.127.0.0.1`` are all seen.
_SPELLED_IPV4 = re.compile(
    r"(?<![0-9])(?=([0-9]{1,3})[.-]([0-9]{1,3})[.-]([0-9]{1,3})[.-]([0-9]{1,3})(?![0-9]))",
    re.ASCII,
)

_PRIVATE_IPV4 = tuple(
    ipaddress.IPv4Network(block) for block in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_PRIVATE_IPV6 = ipaddress.IPv6Network("fc00::/7")
# Cloud metadata services with an address inside the private IPv6 range: Amazon's, Google's and
# Oracle's. Their IPv4 addresses are link-local or public, which no rule here accepts.
_METADATA_IPV6 = tuple(
    ipaddress.IPv6Network(block) for block in ("fd00:ec2::/32", "fd20:ce::/32", "fd00:c1::/32")
)
_LOOPBACK_SUFFIXES = (".localhost", ".localdomain")
_METADATA_LABELS = frozenset({"metadata", "instance-data"})
# Names a container runtime gives the machine it runs on, so each machine means itself by them.
_THIS_MACHINE_SUFFIXES = (".docker.internal", ".containers.internal")
# API Management's names in each Azure cloud. A gateway there isn't a model server, and would be
# sent the prompts and the key meant for one.
_API_MANAGEMENT_SUFFIXES = (".azure-api.net", ".azure-api.us", ".azure-api.cn")
# Public DNS services that answer with loopback, or with whatever address a name spells.
_ADDRESS_NAME_SERVICES = (
    "nip.io", "sslip.io", "xip.io", "traefik.me", "localtest.me", "lvh.me", "vcap.me",
    "lacolhost.com",
)

NOT_AN_ADDRESS = (
    "Give the server's HTTPS address: one host name or private IP address, a port if it isn't "
    "443, and a plain base path such as /v1 if the server needs one. It can't hold a user name, "
    "a query or encoded characters"
)
NEVER_ALLOWED = (
    "MOSAIC never lets a gateway call this address, approved or not. It's a name or address of "
    "the gateway's own machine, a link-local or cloud metadata service, or the Kubernetes API"
)
A_GATEWAY = (
    "This is an API Management gateway's own address, not a model server's. Give the model "
    "server's address"
)
SPELLS_AN_ADDRESS = (
    "This name spells an IP address, and some DNS services answer with whatever address a name "
    "spells. Give the server's own name or its private address"
)
NOT_PRIVATE = (
    "Give the server's host name, or its address in a private range: 10.x.x.x, 172.16 to 172.31, "
    "192.168.x.x, or an IPv6 address starting fc or fd. Write it in its usual form"
)


@dataclass(frozen=True)
class PrivateAddress:
    """One admitted server address. ``authority`` is what an administrator approves."""

    host: str
    port: int
    path: str

    @property
    def authority(self) -> str:
        """The exact host and port, always with the port, so 443 is approved in words too."""

        return f"{self._bracketed}:{self.port}"

    @property
    def base_url(self) -> str:
        """The backend address, without the operation path."""

        return f"https://{self._bracketed}{'' if self.port == 443 else f':{self.port}'}{self.path}"

    @property
    def _bracketed(self) -> str:
        return f"[{self.host}]" if ":" in self.host else self.host


def admit_private_chat_url(url: str) -> PrivateAddress:
    """The exact address ``url`` names, or a ``ValueError`` that says why it's refused.

    It says nothing about where a name leads. The customer's DNS and network rules decide that.
    """

    match = _URL.fullmatch(url)
    if match is None:
        raise ValueError(NOT_AN_ADDRESS)
    port = int((match["port"] or ":443")[1:])
    if port > 65535:
        raise ValueError(NOT_AN_ADDRESS)
    host = match["host"]
    admitted = _ipv6(host[1:-1]) if host.startswith("[") else _name_or_ipv4(host.lower())
    return PrivateAddress(admitted, port, _base_path(match["path"] or ""))


def _base_path(path: str) -> str:
    segments = [segment for segment in path.split("/") if segment]
    if (
        "//" in path
        or len(segments) > MAX_BASE_PATH_SEGMENTS
        or not all(BASE_PATH_SEGMENT.fullmatch(segment) for segment in segments)
    ):
        raise ValueError(NOT_AN_ADDRESS)
    if [segment.lower() for segment in segments[-2:]] == ["chat", "completions"]:
        raise ValueError(
            "Give the base address without /chat/completions. MOSAIC adds that part itself"
        )
    return "/" + "/".join(segments or ["v1"])


def _ipv6(text: str) -> str:
    try:
        address = ipaddress.IPv6Address(text)
    except ValueError:
        raise ValueError(NOT_AN_ADDRESS) from None
    if any(address in network for network in _METADATA_IPV6) or address.is_loopback or (
        address.is_link_local
    ):
        raise ValueError(NEVER_ALLOWED)
    if address not in _PRIVATE_IPV6 or str(address) != text:
        raise ValueError(NOT_PRIVATE)
    return text


def _name_or_ipv4(host: str) -> str:
    labels = host.split(".")
    if _NUMERIC_LABEL.fullmatch(labels[-1]):
        return _ipv4(host)
    if len(host) > 253 or not all(_LABEL.fullmatch(label) for label in labels):
        raise ValueError(NOT_AN_ADDRESS)
    if (
        host in {"localhost", "ip6-localhost", "ip6-loopback", "kubernetes"}
        or host.endswith(_LOOPBACK_SUFFIXES)
        or host.endswith(_THIS_MACHINE_SUFFIXES)
        or labels[0] in _METADATA_LABELS
        or f"{host}.".startswith("kubernetes.default.")
    ):
        raise ValueError(NEVER_ALLOWED)
    if host.endswith(_API_MANAGEMENT_SUFFIXES):
        raise ValueError(A_GATEWAY)
    if _spells_refused_address(host) or any(
        host == name or host.endswith(f".{name}") for name in _ADDRESS_NAME_SERVICES
    ):
        raise ValueError(SPELLS_AN_ADDRESS)
    if len(labels) < 2:
        raise ValueError(
            "Give the server's full name, such as vllm.models.svc.cluster.local. A one-word name "
            "can mean a different machine on each network"
        )
    return host


def _ipv4(host: str) -> str:
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        raise ValueError(NOT_PRIVATE) from None
    if address.is_loopback or address.is_link_local or address.is_unspecified:
        raise ValueError(NEVER_ALLOWED)
    if str(address) != host or not any(address in network for network in _PRIVATE_IPV4):
        raise ValueError(NOT_PRIVATE)
    return host


def _spells_refused_address(host: str) -> bool:
    """Whether a name holds an IPv4 address outside the private ranges, dotted or dashed.

    A Kubernetes pod's name spells its own private address, so those are left alone.
    """

    for quad in _SPELLED_IPV4.findall(host):
        try:
            address = ipaddress.IPv4Address(".".join(str(int(part)) for part in quad))
        except ValueError:
            continue
        if not any(address in network for network in _PRIVATE_IPV4):
            return True
    return False
