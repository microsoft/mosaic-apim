"""Keeps every test on this computer, and from acting as whoever is using it.

The fakes use names such as ``apim-contoso-dev.azure-api.net``, and some of those exist. A test that
goes further than it means to would call a stranger. So name lookups, sockets, httpx and aiohttp
refuse every address but this computer's own, and the test that tried fails and says which.

A test that builds a real Azure sign-in could get a token for the developer's own account, from
``az``, an editor or the environment. So every sign-in in ``azure.identity`` refuses too, before it
starts anything, and the test fails and names the scope. A test that needs a token has
``apim_double.FakeCredential``. Starting ``az`` or ``azd`` is refused as well.

``conftest.py`` installs it, which pytest loads before any test, and ``scripts/tests/__init__.py``
does for the script tests. Those can run in a plain Python, so this file needs no package. It covers
this process only: any other program that a test starts isn't held back.
"""

import functools
import http.client
import importlib
import ipaddress
import os
import re
import socket
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import PureWindowsPath
from typing import Any
from urllib.parse import urlsplit

# Everything a test tried, in case the code under test caught the refusal.
tried: list[str] = []
_RULE = "Tests may only call this computer, and never sign in as the person using it."
_AZURE_PROGRAMS = {"az", "azd"}
_PYTHON = re.compile(r"(python|pythonw|py|pypy)[\d.]*")
_SHELLS = {"cmd", "sh", "bash", "pwsh", "powershell"}
# What can stand between two words in a shell's text. ``@`` keeps cmd from showing a command.
_BETWEEN = re.compile(r"[\s\"'`&|;()<>{}@^]+")


class NetworkRefused(BaseException):
    """A test tried to reach another computer, or to sign in to Azure.

    Not an ``Exception``, so code that retries or logs what goes wrong lets it through.
    """

    def __init__(self, what: str, more: str = "") -> None:
        super().__init__(f"This test tried to {what}{more}. {_RULE}")
        self.what = what


def _refuse(what: str) -> None:
    tried.append(what)
    raise NetworkRefused(what)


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
    """Run a check before a method or function, with the same arguments.

    They can be given by name, so a check names its own as the original does. The original is kept
    as ``__wrapped__``, where the guard's own tests put something that can't leave this computer.
    """

    @functools.wraps(getattr(owner, name))
    def guarded(*args: Any, **kwargs: Any) -> Any:
        check(*args, **kwargs)
        return guarded.__wrapped__(*args, **kwargs)  # type: ignore[attr-defined]

    setattr(owner, name, guarded)


def _stem(word: object) -> str:
    return PureWindowsPath(os.fsdecode(word)).stem.casefold()  # type: ignore[arg-type]


def _module(options: Iterable[str]) -> str:
    """The module that Python runs, from what follows its name. Not a script's own options."""

    rest = iter(options)
    for word in rest:
        if not word.startswith("-"):
            break
        if word == "--check-hash-based-pycs":
            next(rest, None)
        if word.startswith("--"):
            continue
        # Several can share one dash: ``-IBm``. A value follows its letter, or is the next word.
        for at, letter in enumerate(word[1:], 2):
            if letter == "c":
                return ""
            if letter == "m":
                return word[at:] or next(rest, "")
            if letter in "WX":
                if not word[at:]:
                    next(rest, None)
                break
    return ""


def _check_program(
    _popen: object,
    args: Any,
    bufsize: object = -1,
    executable: Any = None,
    stdin: object = None,
    stdout: object = None,
    stderr: object = None,
    preexec_fn: object = None,
    close_fds: object = True,
    shell: object = False,
    *_rest: object,
    **_options: object,
) -> None:
    """Refuse Azure's command lines.

    A shell gets its programs as text, such as ``cmd /c echo ready && az login``, and any word of
    that can be one. So there, ``az`` is refused as a mere argument too.
    """

    one = isinstance(args, str | bytes | os.PathLike)
    words = [os.fsdecode(word) for word in ([args] if one else args)]
    # With ``executable``, the first word is only what the program is told it's called.
    programs = [*words[:1], *([] if executable is None else [os.fsdecode(executable)])]
    commands = [(program, words[1:]) for program in programs]
    if shell or isinstance(args, str) or not _SHELLS.isdisjoint(map(_stem, programs)):
        text = _BETWEEN.split(" ".join(words))
        commands += [(word, text[at:]) for at, word in enumerate(text, 1)]
    for program, rest in commands:
        name = _stem(program)
        if name in _AZURE_PROGRAMS:
            _refuse(f"run {name}")
        # What ``az`` itself starts.
        if _PYTHON.fullmatch(name) and f"{_module(rest)}.".startswith("azure.cli."):
            _refuse("run az")


def _check_name(host: object = None, *_args: object, **_kwargs: object) -> None:
    # An address needs no lookup. Connecting to it is refused.
    text = host.decode(errors="replace") if isinstance(host, bytes) else str(host)
    if not _is_here(host) and _address(text) is None:
        _refuse_host(host)


def _check_host(host: object, *_args: object, **_kwargs: object) -> None:
    if not _is_here(host):
        _refuse_host(host)


def _check_request(_transport: object, request: Any) -> None:
    _check_host(request.url.host)


def _check_aiohttp(_connector: object, req: Any, *_args: object, **_kwargs: object) -> None:
    _check_host(req.url.host)


def _check_tunnel(_connection: object, host: str, *_args: object, **_kwargs: object) -> None:
    """What a proxy is asked to connect to, for https. It can be ``host:port``."""

    _check_host(host if _address(host) else urlsplit(f"//{host}").hostname)


def _check_target(
    _connection: object, method: object, url: str, *_args: object, **_kwargs: object
) -> None:
    """A proxy is given the whole address, for http. Any other server is given only the path."""

    target = urlsplit(url)
    if target.scheme:
        _check_host(target.hostname)


def _package(name: str) -> Any:
    """A package, or None in a Python without it, where no code can use it either."""

    try:
        return importlib.import_module(name)
    except ModuleNotFoundError:
        return None


def install() -> None:
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        _replace(socket, name, _check_name)
    # These ask for the name of an address, so an address is refused too.
    _replace(socket, "gethostbyaddr", _check_host)
    _replace(socket, "getnameinfo", lambda address, *_flags: _check(address))
    for name in ("connect", "connect_ex"):
        _replace(socket.socket, name, lambda _socket, address: _check(address))
    # The address comes last, after optional flags.
    _replace(socket.socket, "sendto", lambda _socket, _data, *rest: _check(rest[-1]))
    if sys.platform == "win32":
        from asyncio.windows_events import IocpProactor

        # The event loop on Windows connects through these, not through the socket.
        _replace(IocpProactor, "connect", lambda _self, conn, address: _check(address))
        _replace(
            IocpProactor,
            "sendto",
            lambda _self, conn, buf, flags=0, addr=None: _check(addr),
        )
    else:
        _replace(
            socket.socket,
            "sendmsg",
            lambda _socket, _data, _more=(), _flags=0, address=None: _check(address),
        )
    # The event loop starts its programs through this too.
    _replace(subprocess.Popen, "__init__", _check_program)
    # A proxy on this computer would pass a call on, so what it's asked for is checked as well.
    # urllib and requests both end up here.
    _replace(http.client.HTTPConnection, "set_tunnel", _check_tunnel)
    _replace(http.client.HTTPConnection, "putrequest", _check_target)
    if httpx := _package("httpx"):
        # MockTransport and the test client have transports of their own, so fakes are untouched.
        _replace(httpx.HTTPTransport, "handle_request", _check_request)
        _replace(httpx.AsyncHTTPTransport, "handle_async_request", _check_request)
    if aiohttp := _package("aiohttp"):
        _replace(aiohttp.BaseConnector, "connect", _check_aiohttp)
    for module in filter(None, map(_package, ("azure.identity", "azure.identity.aio"))):
        for name, value in vars(module).items():
            if isinstance(value, type) and name.endswith("Credential"):
                for ask in ("get_token", "get_token_info"):
                    setattr(value, ask, _refuse_sign_in)
