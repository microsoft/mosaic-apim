"""No test may reach a real address. This checks the guard in ``network_guard.py``."""

from __future__ import annotations

import asyncio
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
from apim_double import SERVICE_NAME, FakeCredential
from mosaic_api import main
from mosaic_api.config import Environment
from network_guard import NetworkRefused

# Reserved, so that nothing answers there even if the guard is broken.
NAME, ADDRESS = "guard.invalid", "192.0.2.1"
SECONDS = 2.0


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


@pytest.fixture
def _no_program_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """So that a broken guard can't sign in here either: these types start ``az`` and others."""

    def refuse(*args: object, **_kwargs: object) -> None:
        raise AssertionError(f"This would start {args}")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", refuse)


@pytest.mark.usefixtures("_no_program_starts")
@pytest.mark.parametrize("sign_in", SIGN_INS)
def test_no_azure_sign_in_gives_a_token(sign_in: type) -> None:
    # Not constructed, because each takes other settings, and none is needed to be refused.
    credential = object.__new__(sign_in)
    for ask in ("get_token", "get_token_info"):
        with refused(SCOPE, "sign in to Azure for"):
            getattr(credential, ask)(SCOPE)


@pytest.mark.usefixtures("_no_program_starts")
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
    ],
    ids=["path", "azd", "name", "shell", "cmd", "sh"],
)
def test_the_azure_programs_arent_started(
    program: str, command: Any, options: dict[str, Any]
) -> None:
    with refused(program, "run"):
        subprocess.run(command, capture_output=True, timeout=30, **options)


async def test_the_azure_programs_arent_started_by_the_event_loop_either() -> None:
    with refused("az", "run"):
        await asyncio.create_subprocess_exec("Z:/nowhere/az.cmd", "not-a-command")


def test_other_programs_still_start() -> None:
    ran = subprocess.run([sys.executable, "-c", "print('az')"], capture_output=True, timeout=30)
    assert ran.stdout.split() == [b"az"]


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


async def test_this_computer_can_still_be_called() -> None:
    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nhere")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    async with server:
        port = server.sockets[0].getsockname()[1]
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
    assert len(lines) == 5, lines
    (tmp_path / "conftest.py").write_text("\n".join(lines), encoding="utf-8")
    (tmp_path / "test_inner.py").write_text(
        f"""
import contextlib, httpx

def test_uncaught():
    httpx.get("https://{NAME}/", timeout={SECONDS})

def test_caught():
    with contextlib.suppress(BaseException):
        httpx.get("https://{NAME}/", timeout={SECONDS})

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

    assert "2 failed, 1 passed" in ran.stdout, ran.stdout + ran.stderr
    assert f"This test tried to reach {NAME}. Tests may" in ran.stdout
    assert f"This test tried to reach {NAME}, and something caught the refusal" in ran.stdout
