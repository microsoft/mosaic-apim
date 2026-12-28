"""No test may reach a real address. This checks the guard in ``network_guard.py``."""

from __future__ import annotations

import asyncio
import http.client
import importlib
import ntpath
import os
import re
import socket
import subprocess
import sys
import urllib.request
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import azure.identity
import azure.identity.aio
import httpx
import network_guard
import pytest
import requests
from apim_double import SERVICE_NAME, FakeCredential
from mosaic_api import main
from mosaic_api.config import Environment
from network_guard import NetworkRefused

# The pytest console entry point doesn't put the repository root on sys.path.
sys.path.append(str(Path(__file__).parents[3]))
mosaic_entra = importlib.import_module("scripts.mosaic_entra")

# Reserved, so that nothing answers there even if the guard is broken.
NAME, ADDRESS = "guard.invalid", "192.0.2.1"
SECONDS = 2.0


def _name(host: Any, *_rest: object, **_options: object) -> object:
    """What has to be looked up. An address doesn't, and connecting to it is another way out."""

    name = host.decode() if isinstance(host, bytes) else host
    return None if name == ADDRESS else name


# Every way out that the guard wraps, with the host that a call to it names.
WAYS_OUT: list[tuple[Any, str, Callable[..., object]]] = [
    (socket, "getaddrinfo", _name),
    (socket, "gethostbyname", _name),
    (socket, "gethostbyname_ex", _name),
    (socket, "gethostbyaddr", lambda host: host),
    (socket, "getnameinfo", lambda address, _flags: address[0]),
    (socket.socket, "connect", lambda _socket, address: address[0]),
    (socket.socket, "connect_ex", lambda _socket, address: address[0]),
    (socket.socket, "sendto", lambda _socket, _data, *rest: rest[-1][0]),
]
if sys.platform == "win32":
    from asyncio.windows_events import IocpProactor

    WAYS_OUT.append((IocpProactor, "connect", lambda _self, _conn, address: address[0]))
    WAYS_OUT.append(
        (IocpProactor, "sendto", lambda _self, _conn, _buf, _flags=0, addr=None: addr[0])
    )
THIS_COMPUTER = {None, "", "localhost", "127.0.0.1", "::1", socket.gethostname()}


@pytest.fixture(autouse=True)
def _nothing_leaves_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Under the guard, so that a broken one can't call anyone, or start anything but Python.

    It fails if one of these isn't guarded at all. It isn't under httpx, aiohttp or a proxy's
    connection, which all end up at a socket, or under the sign-ins, which the guard replaces.
    """

    def under(owner: Any, name: str, asked_for: Callable[..., object], allowed: set[Any]) -> None:
        original = getattr(owner, name).__wrapped__

        def stand_in(*args: Any, **kwargs: Any) -> Any:
            if asked_for(*args, **kwargs) not in allowed:
                raise AssertionError(f"The guard let {name} through")
            return original(*args, **kwargs)

        monkeypatch.setattr(getattr(owner, name), "__wrapped__", stand_in)

    def program(_popen: object, args: Any, *_rest: object, **options: Any) -> object:
        return args[0] if isinstance(args, list) and not options.get("shell") else args

    for owner, name, host in WAYS_OUT:
        under(owner, name, host, THIS_COMPUTER)
    under(subprocess.Popen, "__init__", program, {sys.executable})


@pytest.fixture
def _broken_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(network_guard, "_is_here", lambda _host: True)
    monkeypatch.setattr(network_guard, "_stem", lambda _word: "")


@pytest.mark.usefixtures("_broken_guard")
def test_a_broken_guard_still_reaches_nobody() -> None:
    for call in (_socket, _connect_ex, _datagram, _name_of, socket.gethostbyaddr):
        with pytest.raises(AssertionError, match="The guard let"):
            call(ADDRESS)
    for look_up in (_socket, socket.gethostbyname, socket.gethostbyname_ex):
        with pytest.raises(AssertionError, match="The guard let"):
            look_up(NAME)
    for command in (["Z:/nowhere/az.cmd"], [Path("/nowhere/az")]):
        with pytest.raises(AssertionError, match="The guard let"):
            subprocess.run(command)
    with pytest.raises(AssertionError, match="The guard let"):
        subprocess.run("az not-a-command", shell=True)


@pytest.mark.usefixtures("_broken_guard")
async def test_a_broken_guard_still_reaches_nobody_from_the_event_loop() -> None:
    for host in (NAME, ADDRESS):
        with pytest.raises(AssertionError, match="The guard let"):
            await _stream(host)
    with pytest.raises(AssertionError, match="The guard let"):
        await asyncio.create_subprocess_exec("Z:/nowhere/az.cmd", "not-a-command")


@contextmanager
def refused(host: str, what: str = "reach") -> Iterator[None]:
    """The call inside is refused, and doesn't count against the test that means it."""

    with pytest.raises(NetworkRefused, match=re.escape(f"tried to {what} {host}.")):
        yield
    assert network_guard.tried == [f"{what} {host}"]
    network_guard.tried.clear()


def _httpx(host: str) -> None:
    with httpx.Client(timeout=SECONDS) as client:
        client.get(f"https://{host}/")


def _urllib(host: str) -> None:
    urllib.request.urlopen(f"http://{host}/", timeout=SECONDS)


# On this computer, with nothing listening. A real one would pass the call on.
PROXIES = dict.fromkeys(("http", "https"), "http://127.0.0.1:9")


def _urllib_proxied(url: str) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(PROXIES))
    opener.open(url, timeout=SECONDS)


def _requests_proxied(url: str) -> None:
    requests.get(url, proxies=PROXIES, timeout=SECONDS)


def _socket(host: str) -> None:
    socket.create_connection((host, 443), timeout=SECONDS)


def _connect_ex(host: str) -> None:
    with socket.socket() as connection:
        connection.settimeout(SECONDS)
        connection.connect_ex((host, 443))


def _datagram(host: str) -> None:
    with socket.socket(type=socket.SOCK_DGRAM) as connection:
        connection.sendto(b"", (host, 9))


async def _httpx_async(host: str) -> None:
    async with httpx.AsyncClient(timeout=SECONDS) as client:
        await client.post(f"https://{host}/", json={})


async def _aiohttp(host: str) -> None:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(SECONDS)) as client:
        await client.get(f"https://{host}/")


async def _stream(host: str) -> None:
    # On Windows this connects without ``socket.connect``, and an address skips the name lookup.
    await asyncio.wait_for(asyncio.open_connection(host, 443), SECONDS)


@pytest.mark.parametrize("host", [NAME, ADDRESS])
@pytest.mark.parametrize("call", [_httpx, _urllib, _socket, _connect_ex, _datagram])
def test_a_call_to_another_computer_is_refused(call: Callable[[str], None], host: str) -> None:
    with refused(host):
        call(host)


@pytest.mark.parametrize("host", [NAME, ADDRESS])
@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("call", [_urllib_proxied, _requests_proxied])
def test_a_proxy_on_this_computer_doesnt_hide_another(
    call: Callable[[str], None], scheme: str, host: str
) -> None:
    with refused(host):
        call(f"{scheme}://{host}/")


@pytest.mark.parametrize("host", [NAME, ADDRESS])
@pytest.mark.parametrize("call", [_httpx_async, _aiohttp, _stream])
async def test_an_async_call_to_another_computer_is_refused(
    call: Callable[[str], Awaitable[None]], host: str
) -> None:
    with refused(host):
        await call(host)


async def test_the_fake_gateways_own_address_is_refused() -> None:
    """It exists, and isn't ours. A test called it on 28 December 2026."""

    gateway = f"{SERVICE_NAME}.azure-api.net"
    with refused(gateway):
        _httpx(gateway)
    with refused(gateway):
        await _httpx_async(gateway)


# -- signing in to Azure as whoever is at this computer -----------------------------------------

SCOPE = "https://vault.azure.net/.default"
SIGN_INS = [
    pytest.param(value, id=f"{module.__name__}.{name}")
    for module in (azure.identity, azure.identity.aio)
    for name, value in vars(module).items()
    if isinstance(value, type) and name.endswith("Credential")
]


@pytest.mark.parametrize("sign_in", SIGN_INS)
def test_no_azure_sign_in_gives_a_token(sign_in: type) -> None:
    # Not constructed, because each takes other settings, and none is needed to be refused.
    credential = object.__new__(sign_in)
    for ask in ("get_token", "get_token_info"):
        with refused(SCOPE, "sign in to Azure for"):
            getattr(credential, ask)(SCOPE)


async def test_the_sign_ins_mosaic_and_its_scripts_use_are_refused() -> None:
    for sign_in in (
        azure.identity.aio.DefaultAzureCredential,
        azure.identity.aio.ManagedIdentityCredential,
        azure.identity.aio.AzureCliCredential,
    ):
        async with sign_in() as credential:
            with refused(SCOPE, "sign in to Azure for"):
                await credential.get_token(SCOPE)


@pytest.mark.parametrize(
    ("program", "command", "options"),
    [
        ("az", ["Z:/nowhere/az.cmd", "not-a-command"], {}),
        ("azd", [Path("/nowhere/bin/azd"), "not-a-command"], {}),
        ("az", ["az", "not-a-command"], {}),
        ("az", "az not-a-command", {"shell": True}),
        ("az", ["cmd", "/c", "az not-a-command"], {}),
        ("az", ["sh", "-c", "exec az not-a-command"], {}),
        ("az", "echo ready && az not-a-command", {"shell": True}),
        ("azd", "echo ready;azd not-a-command", {"shell": True}),
        ("az", "echo $(az not-a-command)", {"shell": True}),
        ("az", '"Z:/no where/az.cmd" not-a-command', {"shell": True}),
        ("az", ["cmd", "/c", "echo ready&az not-a-command"], {}),
        ("az", ["not-its-name", "not-a-command"], {"executable": "Z:/nowhere/az.cmd"}),
        ("az", ["Z:/nowhere/python.exe", "-m", "azure.cli", "not-a-command"], {}),
        ("az", "Z:/nowhere/python.exe -m azure.cli not-a-command", {"shell": True}),
        ("az", ["cmd", "/c", "@az not-a-command"], {}),
        ("azd", ["cmd", "/c", "echo ready&@azd not-a-command"], {}),
        ("az", ["not-its-name", "-c", "az not-a-command"], {"executable": "/nowhere/sh"}),
        ("az", ["/nowhere/python3.12", "-W", "ignore", "-IBmazure.cli", "not-a-command"], {}),
        ("az", ["not-its-name", "-Xutf8", "-m", "azure.cli"], {"executable": "/nowhere/python3"}),
    ],
    ids=[
        "path",
        "azd",
        "name",
        "shell",
        "cmd",
        "sh",
        "second in a shell",
        "after a semicolon",
        "inside another command",
        "quoted",
        "second in cmd",
        "under another name",
        "module",
        "module in a shell",
        "silenced in cmd",
        "silenced and second in cmd",
        "shell under another name",
        "module after other options",
        "module under another name",
    ],
)
def test_the_azure_programs_arent_started(
    program: str, command: Any, options: dict[str, Any]
) -> None:
    with refused(program, "run"):
        subprocess.run(command, capture_output=True, timeout=30, **options)


async def test_the_azure_programs_arent_started_by_the_event_loop_either() -> None:
    with refused("az", "run"):
        await asyncio.create_subprocess_exec("Z:/nowhere/az.cmd", "not-a-command")


@pytest.mark.parametrize("program", ["az", "azd"])
def test_the_entra_scripts_own_commands_arent_started(
    program: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows it starts the Azure CLI's Python in place of ``az.cmd``."""

    monkeypatch.setattr(mosaic_entra.shutil, "which", lambda name: f"Z:/no where/bin/{name}.cmd")
    windows = SimpleNamespace(name="nt", path=ntpath, pardir="..", environ={})
    monkeypatch.setattr(mosaic_entra, "os", windows)
    with refused(program, "run"):
        mosaic_entra.run_json_command([program, "not-a-command"], "nothing")


def test_other_programs_still_start() -> None:
    # Only the program counts, and the module that Python runs. Not what they are given.
    given = ["az", "-m", "azure.cli"]
    command = [sys.executable, "-c", "import sys; print(*sys.argv[1:])", *given]
    ran = subprocess.run(args=command, capture_output=True, timeout=30)
    assert ran.stdout.decode().split() == given


def test_a_test_app_signs_in_with_the_fake() -> None:
    for environment in Environment:
        settings = SimpleNamespace(environment=environment)
        assert isinstance(main._credential(settings), FakeCredential)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("look_up", "more"),
    [
        ("gethostbyname", ()),
        ("gethostbyname_ex", ()),
        ("gethostbyaddr", ()),
        ("getaddrinfo", (443,)),
    ],
)
def test_a_name_isnt_looked_up(look_up: str, more: tuple[int, ...]) -> None:
    with refused(NAME):
        getattr(socket, look_up)(NAME, *more)


def _name_of(address: str) -> None:
    socket.getnameinfo((address, 443), 0)


@pytest.mark.parametrize("look_up", [socket.gethostbyaddr, _name_of])
def test_the_name_of_an_address_isnt_looked_up(look_up: Callable[[str], object]) -> None:
    with refused(ADDRESS):
        look_up(ADDRESS)


async def test_this_computer_can_still_be_called() -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nhere")
        await writer.drain()
        writer.close()

    def by_name() -> bytes:
        # What wraps a method takes its arguments by the names it had.
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=SECONDS)
        connection.putrequest(method="GET", url="/")
        connection.endheaders()
        return connection.getresponse().read()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
        assert await asyncio.to_thread(by_name) == b"here"
        assert socket.getaddrinfo(host="127.0.0.1", port=port)
        async with httpx.AsyncClient(timeout=SECONDS) as client:
            assert (await client.get(f"http://127.0.0.1:{port}/")).text == "here"
            assert (await client.get(f"http://localhost:{port}/")).text == "here"
        said = await asyncio.to_thread(httpx.get, f"http://127.0.0.1:{port}/", timeout=SECONDS)
        assert said.text == "here"


def test_a_refusal_fails_the_test_even_if_the_code_catches_it(tmp_path: Path) -> None:
    here = Path(__file__).parent
    conftest = (here / "conftest.py").read_text(encoding="utf-8")
    # The same lines the real tests use.
    lines = [line for line in conftest.splitlines() if "network_guard" in line]
    assert len(lines) == 6, lines
    # Under the guard there too.
    under = """
import socket
def _blocked(*args, **_options):
    raise AssertionError(f"The guard let {args} through")
socket.getaddrinfo = socket.socket.connect = _blocked
"""
    (tmp_path / "conftest.py").write_text("\n".join([under, *lines]), encoding="utf-8")
    (tmp_path / "test_inner.py").write_text(
        f"""
import contextlib, httpx, pytest

def call():
    httpx.get("https://{NAME}/", timeout={SECONDS})

@pytest.fixture
def calls():
    call()

def test_uncaught():
    call()

def test_uncaught_in_a_fixture(calls):
    pass

def test_caught():
    with contextlib.suppress(BaseException):
        call()

def test_caught_before_it_fails_for_another_reason():
    with contextlib.suppress(BaseException):
        call()
    raise AssertionError("another reason")

def test_offline():
    pass
""",
        encoding="utf-8",
    )
    ran = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", str(tmp_path)],
        env={**os.environ, "PYTHONPATH": str(here)},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )

    # One error is the fixture's. The other is the refusal that the last failure would have hidden.
    assert "3 failed, 1 passed, 2 errors" in ran.stdout, ran.stdout + ran.stderr
    assert f"This test tried to reach {NAME}. Tests may" in ran.stdout
    assert f"This test tried to reach {NAME}, and something caught the refusal" in ran.stdout
