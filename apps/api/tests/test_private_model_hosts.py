"""Which private model addresses an administrator can approve, and every spelling that is refused.

Written before the code that admits an address. A private address is a way around the public-host
rules, so what it can never reach matters more than what it can.
"""

# ruff: noqa: RUF001  (look-alike characters are what these tests send)

import ipaddress
import socket
from collections.abc import Iterator

import pytest
from mosaic_api.integrations.generative_protocols import admit_custom_chat_url
from mosaic_api.integrations.private_hosts import admit_private_chat_url


@pytest.fixture(autouse=True)
def no_name_is_ever_resolved(monkeypatch: pytest.MonkeyPatch) -> None:
    """MOSAIC can't see the customer's DNS, so an answer it got would prove nothing."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("MOSAIC resolved a private host's name")

    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "create_connection"):
        monkeypatch.setattr(socket, name, refuse)


@pytest.mark.parametrize(
    ("url", "authority", "base"),
    [
        ("https://vllm.plant.internal", "vllm.plant.internal:443", "https://vllm.plant.internal/v1"),
        (
            "https://vllm.plant.internal:8443/v1",
            "vllm.plant.internal:8443",
            "https://vllm.plant.internal:8443/v1",
        ),
        ("https://VLLM.Plant.Local/", "vllm.plant.local:443", "https://vllm.plant.local/v1"),
        (
            "https://vllm.models.svc.cluster.local:8000",
            "vllm.models.svc.cluster.local:8000",
            "https://vllm.models.svc.cluster.local:8000/v1",
        ),
        # A pod's own name spells its private address, which is an address this rule accepts.
        (
            "https://10-244-1-5.models.pod.cluster.local:8000",
            "10-244-1-5.models.pod.cluster.local:8000",
            "https://10-244-1-5.models.pod.cluster.local:8000/v1",
        ),
        # A public-looking name can answer privately inside a customer's network.
        ("https://nim.example.com:443", "nim.example.com:443", "https://nim.example.com/v1"),
        ("https://10.0.0.5:8000", "10.0.0.5:8000", "https://10.0.0.5:8000/v1"),
        ("https://172.31.255.1", "172.31.255.1:443", "https://172.31.255.1/v1"),
        ("https://192.168.1.20/openai/v1/", "192.168.1.20:443", "https://192.168.1.20/openai/v1"),
        ("https://[fd12:3456::1]:8000", "[fd12:3456::1]:8000", "https://[fd12:3456::1]:8000/v1"),
    ],
)
def test_an_exact_private_address_is_admitted(url: str, authority: str, base: str) -> None:
    address = admit_private_chat_url(url)
    assert (address.authority, address.base_url) == (authority, base)
    # Its own base address is what is stored, so it has to be admitted again as itself.
    assert admit_private_chat_url(address.base_url) == address


LOOPBACK = [
    "localhost",
    "LOCALHOST",
    "vllm.localhost",
    "localhost.localdomain",
    "vllm.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "127.0.0.1",
    "127.1.2.3",
    "[::1]",
]
LINK_LOCAL = ["169.254.169.254", "169.254.0.1", "[fe80::1]", "[febf::1]"]
METADATA = [
    "metadata",
    "metadata.google.internal",
    "METADATA.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
    "instance-data.ec2.internal",
    "168.63.129.16",
    "100.100.100.200",
    # Amazon's, Google's and Oracle's IPv6 metadata addresses are inside the private range.
    "[fd00:ec2::254]",
    "[fd00:ec2::23]",
    "[fd20:ce::254]",
    "[fd00:c1::a9fe:a9fe]",
]
KUBERNETES_API = [
    "kubernetes",
    "kubernetes.default",
    "kubernetes.default.svc",
    "kubernetes.default.svc.cluster.local",
]
API_MANAGEMENT = [
    "other-service.azure-api.net",
    "OTHER-SERVICE.AZURE-API.NET",
    "other-service.privatelink.azure-api.net",
    "other-service.azure-api.us",
    "other-service.azure-api.cn",
]
THIS_MACHINE = ["host.docker.internal", "gateway.docker.internal", "host.containers.internal"]
SPECIAL = ["0.0.0.0", "[::]", "224.0.0.1", "255.255.255.255", "[ff02::1]", "100.64.0.1"]
PUBLIC = ["8.8.8.8", "[2001:4860:4860::8888]", "192.0.2.1", "172.32.0.1", "192.169.0.1"]
SPELLED = [
    # Decimal, octal, hexadecimal and short forms of loopback and of an accepted address.
    "2130706433",
    "017700000001",
    "0x7f000001",
    "0X7F000001",
    "127.1",
    "0177.0.0.1",
    "0x7f.0.0.1",
    "127.0.0.0x1",
    "10.1",
    "10.0.0.01",
    "10.0.0.010",
    "0xa.0.0.5",
    "167772165",
    "10.0.0.256",
    "10.0.0.5.",
    # Names that public DNS services answer with the address they spell.
    "127.0.0.1.nip.io",
    "127-0-0-1.sslip.io",
    "7f000001.nip.io",
    "10.0.0.5.nip.io",
    "localtest.me",
    "vllm.lvh.me",
    # Or that spell a refused address under any other name.
    "169.254.169.254.plant.internal",
    "10.127.0.0.1.plant.internal",
    "vllm-169-254-169-254.plant.internal",
    "127-0-0-1.plant.internal",
]
IPV6_EMBEDDING = [
    "[::ffff:127.0.0.1]",
    "[::ffff:7f00:1]",
    "[::ffff:169.254.169.254]",
    "[::ffff:10.0.0.5]",
    "[::127.0.0.1]",
    "[64:ff9b::7f00:1]",
    "[64:ff9b::a9fe:a9fe]",
    "[2002:7f00:1::]",
    "[2001:0:7f00:1::]",
]
IPV6_SPELLINGS = [
    "[0:0:0:0:0:0:0:1]",
    "[::0001]",
    "[fe80::1%eth0]",
    "[fe80::1%25eth0]",
    "[fd12:3456::1%25eth0]",
    "[FD12:3456::1]",
    "[fd12:3456:0:0:0:0:0:1]",
    "[fd12:3456:0::1]",
    "[fd12:3456::0001]",
    "[FD00:EC2::254]",
    "[fd00:0ec2::254]",
    "[fd12:3456::1",
    "fd12:3456::1",
    "[10.0.0.5]",
    "[v1.fd12]",
]
LOOKALIKES = [
    "１２７.0.0.1",
    "10。0。0。5",
    "ⓛocalhost",
    "ｌｏｃａｌｈｏｓｔ.internal",
    "vllm.plant.ınternal",
    "10.0.0.5%2f",
    "%6cocalhost",
    "127%2e0%2e0%2e1",
    "vllm.plant.internal%00",
]
MALFORMED = [
    "",
    "vllm",
    ".plant.internal",
    "vllm..internal",
    "vllm.plant.internal.",
    "-vllm.plant.internal",
    "vllm-.plant.internal",
    "vllm_1.plant.internal",
    "*.plant.internal",
    "a" * 64 + ".internal",
    ".".join(["a" * 60] * 5),
]


@pytest.mark.parametrize(
    "host",
    [
        *LOOPBACK, *LINK_LOCAL, *METADATA, *KUBERNETES_API, *API_MANAGEMENT, *THIS_MACHINE,
        *SPECIAL, *PUBLIC, *SPELLED, *IPV6_EMBEDDING, *IPV6_SPELLINGS, *LOOKALIKES, *MALFORMED,
    ],
)
@pytest.mark.parametrize("port", ["", ":8443"])
def test_an_address_that_must_never_be_reached_is_refused(host: str, port: str) -> None:
    with pytest.raises(ValueError, match=r"\w"):
        admit_private_chat_url(f"https://{host}{port}/v1")


@pytest.mark.parametrize(
    "url",
    [
        "http://vllm.plant.internal",
        "HTTP://vllm.plant.internal",
        "ftp://vllm.plant.internal",
        "//vllm.plant.internal",
        "vllm.plant.internal",
        "https:vllm.plant.internal",
        "https:/vllm.plant.internal",
        r"https:\\vllm.plant.internal",
        r"https://vllm.plant.internal\@localhost",
        "https://user@vllm.plant.internal",
        "https://user:key@vllm.plant.internal",
        "https://@vllm.plant.internal",
        "https://localhost@vllm.plant.internal",
        "https://vllm.plant.internal#@localhost",
        "https://vllm.plant.internal?x=1",
        "https://vllm.plant.internal/?",
        "https://vllm.plant.internal/#",
        "https://vllm.plant.internal:0",
        "https://vllm.plant.internal:",
        "https://vllm.plant.internal:65536",
        "https://vllm.plant.internal:08443",
        "https://vllm.plant.internal:+443",
        "https://vllm.plant.internal:８４４３",
        "https://vllm.plant.internal:443:80",
        "https://vllm.plant.internal/v1/../admin",
        "https://vllm.plant.internal/v1/./x",
        "https://vllm.plant.internal//v1",
        "https://vllm.plant.internal/v1//",
        "https://vllm.plant.internal/v1%2f..",
        "https://vllm.plant.internal/v1;x",
        "https://vllm.plant.internal/a/b/c/d/e/f/g",
        "https://vllm.plant.internal/v1/chat/completions",
        " https://vllm.plant.internal",
        "https://vllm.plant.internal ",
        "https://vllm.plant.internal\n",
        "https://vllm.plant.internal\t.example.com",
        "https://vllm.pl\nant.internal",
        "https://vllm.plant.internal\x00",
    ],
)
def test_only_https_to_one_plain_base_address_is_admitted(url: str) -> None:
    with pytest.raises(ValueError, match=r"\w"):
        admit_private_chat_url(url)


def _refused_networks() -> Iterator[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    for block in (
        "0.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "192.0.0.0/24",
        "192.0.2.0/24", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4",
        "240.0.0.0/4", "9.0.0.0/8", "11.0.0.0/8", "172.15.0.0/16", "172.32.0.0/16",
        "192.167.0.0/16", "192.169.0.0/16", "::/128", "::1/128", "::ffff:0:0/96", "64:ff9b::/96",
        "100::/64", "2000::/3", "fe80::/10", "fec0::/10", "ff00::/8", "fd00:ec2::/32",
    ):
        yield ipaddress.ip_network(block)


def _spellings(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> Iterator[str]:
    if isinstance(address, ipaddress.IPv6Address):
        yield f"[{address}]"
        yield f"[{address.exploded}]"
        yield f"[{str(address).upper()}]"
        return
    parts = str(address).split(".")
    number = int(address)
    yield str(address)
    yield str(number)
    yield hex(number)
    yield f"0{number:o}"
    yield ".".join(hex(int(part)) for part in parts)
    yield ".".join(f"0{int(part):o}" for part in parts)
    yield f"{parts[0]}.{number & 0xFFFFFF}"
    yield f"{parts[0]}.{parts[1]}.{number & 0xFFFF}"
    yield f"{address}."
    yield f"{address}.nip.io"
    yield f"{str(address).replace('.', '-')}.plant.internal"
    yield f"[::ffff:{address}]"
    yield f"[64:ff9b::{number >> 16:x}:{number & 0xFFFF:x}]"


def test_every_spelling_of_every_refused_range_is_refused() -> None:
    """The first, last and a middle address of each range, in every form a client might send."""

    for network in _refused_networks():
        for index in (0, network.num_addresses // 2, network.num_addresses - 1):
            for host in _spellings(network[index]):
                with pytest.raises(ValueError, match=r"\w"):
                    admit_private_chat_url(f"https://{host}/v1")


def test_an_accepted_address_has_exactly_one_spelling() -> None:
    accepted = []
    for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"):
        address = ipaddress.ip_network(network)[0x1234]
        for host in _spellings(address):
            try:
                accepted.append(admit_private_chat_url(f"https://{host}/v1").host)
            except ValueError:
                continue
    # The dashed name is a name, not the address, so it's the only other thing admitted.
    assert accepted == [
        "10.0.18.52", "10-0-18-52.plant.internal",
        "172.16.18.52", "172-16-18-52.plant.internal",
        "192.168.18.52", "192-168-18-52.plant.internal",
        "fc00::1234",
    ]


@pytest.mark.parametrize(
    "url",
    [
        "https://vllm.plant.internal",
        "https://vllm.plant.local",
        "https://10.0.0.5",
        "https://models.example.com:8443",
        "https://[fd12:3456::1]",
    ],
)
def test_the_public_rules_still_refuse_every_private_address(url: str) -> None:
    with pytest.raises(ValueError, match=r"\w"):
        admit_custom_chat_url(url)
