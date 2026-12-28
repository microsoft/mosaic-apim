"""Fails a test for what ``network_guard.py`` refused, even if the code under test caught it."""

from collections.abc import Generator

import pytest
from network_guard import NetworkRefused, tried


def _watched() -> Generator[None, object, object]:
    """Run one phase of a test, and complain about each refusal that didn't end it."""

    try:
        result = yield
    except NetworkRefused as refusal:
        # It's reported already. An earlier one that was caught isn't.
        if refusal.what in tried:
            tried.remove(refusal.what)
        raise
    if tried:
        what = " and to ".join(dict.fromkeys(tried))
        tried.clear()
        raise NetworkRefused(what, ", and something caught the refusal")
    return result


@pytest.hookimpl(wrapper=True)
def _phase(item: pytest.Item) -> Generator[None, object, object]:
    tried.clear()
    return (yield from _watched())


pytest_runtest_setup = pytest_runtest_call = _phase


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: pytest.Item) -> Generator[None, object, object]:
    # Not cleared first, so a refusal that another failure hid is reported here.
    return (yield from _watched())
