"""Write one month of an Anthropic workspace's usage and cost to a file MOSAIC can import.

An administrator of the Anthropic organization runs this on their own computer, with their own
sign-in, and uploads the file under **Pricing > Billing data**. MOSAIC never gets the sign-in. See
"Anthropic: export a month and upload it" in docs/pricing.md.

**What it uses.** A token from ``ant auth login`` with the ``org:admin`` scope, which it reads from
``ANTHROPIC_AUTH_TOKEN`` and nowhere else. Anthropic has no sign-in that can only read these
figures: whoever holds that token can manage the organization's members, workspaces, API keys,
service accounts and sign-in rules. It expires soon, but what someone sets up with it doesn't.
There is no option for it, because a shell keeps its command lines.

**What it does.** It reads two reports from api.anthropic.com, tokens and cost, for one workspace
and one month. It changes nothing at Anthropic, calls no model, and asks for nothing about who made
a call. It then writes one CSV file, with the workspace's ID, model names, tokens and dollars.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import NoReturn

import httpx
from mosaic_api.billing_pricing import (
    parse_source_month,
    previous_complete_month,
    validate_source_month,
)
from mosaic_api.errors import DomainError
from mosaic_api.integrations.billing_anthropic import (
    Line,
    MonthFigures,
    read_month,
    settles_on,
    template_csv,
)

TOKEN_VARIABLE = "ANTHROPIC_AUTH_TOKEN"
WORKSPACE_ID = re.compile(r"wrkspc_[A-Za-z0-9]+")
NO_TOKEN = (
    f"Set {TOKEN_VARIABLE} to a token with the org:admin scope first. docs/pricing.md has the "
    "commands. This script doesn't read ANTHROPIC_API_KEY or a key from the command line."
)
# Signing out doesn't stop a key. Without a profile's name, it signs out of the active one, which
# can be another, and the token would still work.
_CANCEL_IT = (
    "cancel it, because your shell may have kept it. A token from ant auth login is cancelled by "
    "ant auth logout --profile <profile>, with the profile you signed in with. That's mosaic-costs "
    "if you followed docs/pricing.md. An API key or an Admin API key has to be deleted where it "
    "was made, such as the Claude Console."
)
REFUSED = (
    "That command has something this script doesn't take, or lacks something it needs. The options "
    "are above. What you typed isn't repeated here, because it might be a sign-in. This script "
    f"takes one from {TOKEN_VARIABLE} and nowhere else. If you typed one, {_CANCEL_IT}"
)
# How every key and token of Anthropic's begins.
ANY_SIGN_IN = "sk-ant-"
HOLDS_A_SIGN_IN = (
    "That command holds a sign-in. It isn't repeated here. This script takes one from "
    f"{TOKEN_VARIABLE} and nowhere else. To be safe, {_CANCEL_IT}"
)
CANT_WRITE = (
    "The file can't be written there. Check the folder and its permissions, or choose another "
    "with --output."
)
PART_IS_LEFT = (
    "The file couldn't be written completely, and part of it may still be there. It isn't the "
    "whole month, so don't import it. Remove it before you try again. Without --output, it's "
    "anthropic-YYYY-MM.csv in this folder."
)


class _Parser(argparse.ArgumentParser):
    """A parser whose refusals never repeat what was typed. argparse's own can."""

    def error(self, message: str) -> NoReturn:
        self.refuse(REFUSED)

    def refuse(self, why: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(2, f"{why}\n")


def _token() -> str:
    return os.environ.get(TOKEN_VARIABLE, "").strip()


def today() -> date:
    return datetime.now(UTC).date()


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=60, follow_redirects=False)


def parse(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = _Parser(
        description="Write one month of an Anthropic workspace's usage and cost to a CSV file "
        "for MOSAIC's Pricing > Billing data page. It only reads, and calls no model.",
        epilog=f"The sign-in comes from {TOKEN_VARIABLE}. It can manage your whole Anthropic "
        "organization, so clear it when you're done.",
        # A short form could take a sign-in for a file name or an ID.
        allow_abbrev=False,
    )
    parser.add_argument("--workspace-id", required=True, help="wrkspc_..., from the Claude Console")
    parser.add_argument("--month", help="a finished month, as YYYY-MM. The last one by default")
    parser.add_argument("--output", help="the .csv file to write. It must not exist yet")
    # Before anything is parsed: a value that a later one replaces was typed all the same.
    typed = sys.argv[1:] if arguments is None else arguments
    sign_ins = [sign_in for sign_in in (_token(), ANY_SIGN_IN) if sign_in]
    if any(sign_in in word for word in typed for sign_in in sign_ins):
        parser.refuse(HOLDS_A_SIGN_IN)
    return parser.parse_args(typed)


def _money(amount: Decimal) -> str:
    return f"${amount:,.2f}"


# What a line can lack and still count.
MISSING = {"speed": "speed", "context_window": "prompt length", "inference_geo": "region"}


def summary(figures: MonthFigures) -> str:
    """What the file holds, to compare with the Cost page of the Claude Console."""

    priced: dict[str, list[Line]] = defaultdict(list)
    left_out: dict[str, list[Line]] = defaultdict(list)
    for line in figures.lines:
        of = line.combination
        if line.left_out:
            left_out[line.left_out].append(line)
        else:
            priced[f"{of.model}, {of.inference_geo or 'no region given'}"].append(line)

    def total(lines: list[Line]) -> str:
        charged = sum((line.charged for line in lines), Decimal())
        listed = sum((line.at_list_price for line in lines), Decimal())
        same = charged == listed
        return _money(charged) + ("" if same else f" ({_money(listed)} at list price)")

    said = [f"{figures.month}, {figures.workspace_id}"]
    said += [f"  {name}: {total(lines)}" for name, lines in sorted(priced.items())]
    counted = [line for lines in priced.values() for line in lines]
    for name, words in MISSING.items():
        lines = [line for line in counted if getattr(line.combination, name) is None]
        if lines:
            charged = _money(sum((line.charged for line in lines), Decimal()))
            said.append(f"  Anthropic gave no {words} for tokens that cost {charged}. They count.")
    if left_out:
        said.append("Left out of the rates:")
        said += [f"  {total(lines)}: {reason}" for reason, lines in sorted(left_out.items())]
    said.append(f"In all: {total(list(figures.lines))}")
    return "\n".join(said)


async def read(token: str, workspace_id: str, month: str) -> MonthFigures:
    async with client() as http:
        return await read_month(http, token, workspace_id=workspace_id, month=month)


def _cant_use(output: Path) -> str | None:
    """Why a file can't be written. It doesn't name the path, which could hold a secret."""

    if output.suffix.lower() != ".csv":
        return "--output takes a file name that ends in .csv."
    try:
        if output.exists():
            return (
                "The file to write already exists. Move it, or choose another with --output. "
                "Without that option, it's anthropic-YYYY-MM.csv in this folder."
            )
        if not output.parent.is_dir():
            return "The folder for that file doesn't exist. Create it first."
    except OSError:
        return CANT_WRITE
    return None


def _write(output: Path, content: str) -> str | None:
    """Write the whole file, or say why not. An error's own text would name the path."""

    try:
        file = output.open("x", encoding="utf-8", newline="")
    except OSError:
        return CANT_WRITE
    try:
        with file:
            file.write(content)
    except OSError:
        try:
            output.unlink(missing_ok=True)
        except OSError:
            return PART_IS_LEFT
        return CANT_WRITE
    return None


def run(args: argparse.Namespace) -> int:
    token = _token()
    if not token:
        print(NO_TOKEN, file=sys.stderr)
        return 2
    try:
        month = validate_source_month(args.month, today=today())
    except ValueError:
        last = previous_complete_month(today())
        print(f"--month takes a finished month, as YYYY-MM, such as {last}.", file=sys.stderr)
        return 2
    if not WORKSPACE_ID.fullmatch(args.workspace_id):
        print("A workspace ID starts with wrkspc_. The Claude Console shows it.", file=sys.stderr)
        return 2
    output = Path(f"anthropic-{month}.csv" if args.output is None else args.output)
    if reason := _cant_use(output):
        print(reason, file=sys.stderr)
        return 2

    try:
        figures = asyncio.run(read(token, args.workspace_id, month))
    except DomainError as error:
        print(f"{error.message} No file was written.", file=sys.stderr)
        return 1
    if reason := _write(output, template_csv(figures)):
        print(reason, file=sys.stderr)
        return 1

    print(summary(figures))
    print("Compare that with the Cost page of the Claude Console, for this workspace and month.")
    settled = settles_on(month)
    if today() < settled:
        name = f"{parse_source_month(month)[0]:%B}"
        print(
            f"Anthropic can still correct {name}'s figures, until about {settled.day} "
            f"{settled:%B %Y}. Export the month again after that."
        )
    print(
        f"Wrote {output}. In MOSAIC, open Pricing > Billing data > Import billing file. Choose "
        f"MOSAIC Billing Template, the pricing cloud anthropic, {month}, and the source scope "
        f"{args.workspace_id}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(run(parse()))
