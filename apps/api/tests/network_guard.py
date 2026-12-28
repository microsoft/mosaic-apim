"""Keeps every test on this computer, and from acting as whoever is using it.

The fakes use names such as ``apim-contoso-dev.azure-api.net``, and some of those exist. A test that
goes further than it means to would call a stranger. So name lookups, sockets, httpx and aiohttp
refuse every address but this computer's own, and the test that tried fails and says which.

A test that builds a real Azure sign-in could get a token for the developer's own account, from
``az``, an editor or the environment. So every sign-in in ``azure.identity`` refuses too, before it
starts anything, and the test fails and names the scope. A test that needs a token has
``apim_double.FakeCredential``. Starting ``az`` or ``azd`` is refused as well.

``conftest.py`` installs it, which pytest loads before any test. It covers this process only: any
other program that a test starts isn't held back.
"""

import ipaddress
import os
import socket
import subprocess
import sys
from collections.abc import Callable, Generator
from pathlib import PureWindowsPath
from typing import Any

import aiohttp
import azure.identity
import azure.identity.aio
import httpx
import pytest

# Everything a test tried, in case the code under test caught the refusal.
tried: list[str] = []
_RULE = "Tests may only call this computer, and never sign in as the person using it."
_AZURE_PROGRAMS = {"az", "azd"}
_SHELLS = {"cmd", "sh", "bash", "pwsh", "powershell"}


class NetworkRefused(pytest.fail.Exception):
    """A test tried to reach another computer, or to sign in to Azure.

    Not an ``Exception``, so code that retries or logs what goes wrong lets it through.
    """


def _refuse(what: str) -> None:
    tried.append(what)
    raise NetworkRefused(f"This test tried to {what}. {_RULE}")


def _refuse_host(host: object) -> None:
    name = host.decode(errors="replace") if isinstance(host, bytes) else str(host)
    _refuse(f"reach {name}")


def _refuse_sign_in(_credential: object, *scopes: str, **_options: object) -> None:
    _refuse(f"sign in to Azure for {', '.join(scopes)}")


def _address(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host.strip("[]").partition("%")[0])
    except ValueError:
        return None


def _is_here(host: object) -> bool:
    if host is None:
        return True
    name = host.decode(errors="replace") if isinstance(host, bytes) else str(host)
    address = _address(name)
    if address is not None:
        return address.is_loopback
    return name.casefold().rstrip(".") in {"", "localhost", _OWN_NAME}


_OWN_NAME = socket.gethostname().casefold()


def _check(address: object) -> None:
    """Refuse a socket address on another computer. A Unix socket's is a path, not a pair."""

    if isinstance(address, tuple) and not _is_here(address[0]):
        _refuse_host(address[0])


def _replace(owner: Any, name: str, check: Callable[..., None]) -> None:
    """Run a check before a method or function, with the same arguments."""

    original = getattr(owner, name)

    def guarded(*args: Any, **kwargs: Any) -> Any:
        check(*args, **kwargs)
        return original(*args, **kwargs)

    setattr(owner, name, guarded)


def _stem(word: object) -> str:
    return PureWindowsPath(os.fsdecode(word)).stem.casefold()  # type: ignore[arg-type]


def _check_program(_popen: object, args: Any, *_rest: object, **_options: object) -> None:
    """Refuse Azure's command lines. A shell is given its program as text: ``cmd /c az login``."""

    words = args.split() if isinstance(args, str) else [os.fsdecode(word) for word in args]
    if words and _stem(words[0]) in _SHELLS:
        words = " ".join(words[1:]).split()
    else:
        words = words[:1]
    for program in map(_stem, words):
        if program in _AZURE_PROGRAMS:
            _refuse(f"run {program}")


def _check_name(host: object = None, *_args: object, **_kwargs: object) -> None:
    # An address needs no lookup. Connecting to it is refused.
    text = host.decode(errors="replace") if isinstance(host, bytes) else str(host)
    if not _is_here(host) and _address(text) is None:
        _refuse_host(host)


def _check_request(_transport: object, request: httpx.Request) -> None:
    if not _is_here(request.url.host):
        _refuse_host(request.url.host)


def _check_aiohttp(_connector: object, request: Any, *_args: object, **_kwargs: object) -> None:
    if not _is_here(request.url.host):
        _refuse_host(request.url.host)


def install() -> None:
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        _replace(socket, name, _check_name)
    for name in ("connect", "connect_ex"):
        _replace(socket.socket, name, lambda _socket, address: _check(address))
    # The address comes last, after optional flags.
    _replace(socket.socket, "sendto", lambda _socket, _data, *rest: _check(rest[-1]))
    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor

        # The event loop on Windows connects through these, not through the socket.
        _replace(IocpProactor, "connect", lambda _self, _socket, address: _check(address))
        _replace(
            IocpProactor,
            "sendto",
            lambda _self, _socket, _data, flags=0, addr=None: _check(addr),
        )
    else:
        _replace(
            socket.socket,
            "sendmsg",
            lambda _socket, _data, _more=(), _flags=0, address=None: _check(address),
        )
    # MockTransport and the test client have transports of their own, so fakes are untouched.
    _replace(httpx.HTTPTransport, "handle_request", _check_request)
    _replace(httpx.AsyncHTTPTransport, "handle_async_request", _check_request)
    _replace(aiohttp.BaseConnector, "connect", _check_aiohttp)
    for module in (azure.identity, azure.identity.aio):
        for name, value in vars(module).items():
            if isinstance(value, type) and name.endswith("Credential"):
                for ask in ("get_token", "get_token_info"):
                    setattr(value, ask, _refuse_sign_in)
    # The event loop starts its programs through this too.
    _replace(subprocess.Popen, "__init__", _check_program)


def _complain() -> None:
    """Fail for a refusal that the code under test caught."""

    if tried:
        what = " and to ".join(dict.fromkeys(tried))
        tried.clear()
        raise NetworkRefused(
            f"This test tried to {what}, and something caught the refusal. {_RULE}"
        )


@pytest.hookimpl(wrapper=True)
def _phase(item: pytest.Item) -> Generator[None, object, object]:
    tried.clear()
    result = yield
    _complain()
    return result


pytest_runtest_setup = pytest_runtest_call = _phase


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, object, object]:
    result = yield
    _complain()
    return result
