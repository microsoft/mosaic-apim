"""Refresh MOSAIC's Azure prices for review, as the Price catalog refresh workflow does weekly.

It reads the Azure Retail Prices API once, rebuilds the packaged prices, the published package and
the list of meters that no definition reads, and describes what changed for the pull request. It
never edits ``data/model_catalog.json``: a person adds a model. See docs/pricing.md::

    python -m scripts.price_refresh --description refresh.md

Nothing is written when nothing changed, or when a check fails.
"""

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from mosaic_api.pricing import PriceSeed
from mosaic_api.pricing_catalog import (
    CatalogPackage,
    load_catalog_definitions,
    validate_source_dates,
)
from mosaic_api.retail_catalog import (
    AMOUNT_FIELDS,
    LINE_FIELDS,
    PROVISIONED_METERS,
    PROVISIONED_PRODUCTS,
    Row,
    _dump,
    carry_forward,
    differences,
)

from scripts.price_seed import (
    SEED_PATH,
    RetailReadError,
    build_with_index,
    fetch_service,
    write_seed,
)
from scripts.public_catalog import (
    CATALOG_DIR,
    PACKAGE_PATH,
    RELEASE_PATH,
    build_package,
    update_release,
    write_package,
)

UNREAD_PATH = CATALOG_DIR / "azure-unread-meters.json"
# More than this share of today's prices disappearing means a bad read, not a price change.
MAX_UNLISTED = 0.25
# GitHub refuses a pull request description over 65,536 characters.
MAX_RATE_ROWS = 80
MAX_NEW_METERS = 150
MAX_NOTES = 40
SCREENSHOTS = ("console-pricing", "console-pricing-catalog", "console-pricing-catalog-review")

Amounts = tuple[Any, ...]


@dataclass
class Refresh:
    """What one run found, and what it would write."""

    seed: dict[str, Any]
    package: dict[str, Any]
    unread: dict[str, Any]
    prices_changed: bool
    meters_changed: bool
    package_changed: bool
    description: str
    notes: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.prices_changed or self.meters_changed or self.package_changed


def read_meters() -> dict[str, set[str]]:
    """The meters MOSAIC's definitions read, by product."""

    read: dict[str, set[str]] = defaultdict(set)
    for definition in load_catalog_definitions():
        meters = definition.meters
        if meters is not None:
            read[meters.product].update(
                name
                for name in (meters.input, meters.cached_input, meters.output, meters.provisioned)
                if name
            )
    for product in PROVISIONED_PRODUCTS.values():
        read[product].update(PROVISIONED_METERS.values())
    return read


def unread_meters(listed: dict[str, list[Row]]) -> dict[str, Any]:
    """Every meter the API lists that no definition reads. It has no date, so it changes only
    when the meters or the definitions do."""

    read = read_meters()
    products = {
        product: sorted({str(row["meterName"]) for row in rows} - read.get(product, set()))
        for product, rows in sorted(listed.items())
    }
    return {
        "source": "Azure Retail Prices API: Foundry Models, consumption meters",
        "products": {product: names for product, names in products.items() if names},
    }


def unlisted(notes: Iterable[str]) -> list[str]:
    """The prices this refresh found the API no longer lists, by the ID they're kept under."""

    return [
        name
        for note in notes
        if note.startswith("kept ") and " until " not in note
        for name in [note.removeprefix("kept ")]
        if name.rpartition(".")[2].startswith("last")
    ]


def check_unlisted(current: dict[str, Any], notes: list[str], allow: bool) -> None:
    open_prices = [price for price in current.get("prices", []) if "effectiveUntil" not in price]
    known = {price["id"] for price in open_prices}
    gone = [name for name in unlisted(notes) if name not in known]
    if open_prices and len(gone) > MAX_UNLISTED * len(open_prices) and not allow:
        raise RetailReadError(
            f"The API no longer lists {len(gone)} of {len(open_prices)} prices. That's more than "
            "a price change explains, so nothing was written. If it's right, run the workflow "
            "again with allow_large_change"
        )


def _code(value: object) -> str:
    """Text from the API, as inert Markdown inside a table cell."""

    text = " ".join(str(value).split()).replace("`", "'").replace("|", "/")
    return f"`{text}`"


def _rates(seed: dict[str, Any]) -> dict[tuple[Any, ...], dict[str, Amounts]]:
    """Each line's prices in effect, by region, with ``*`` for every other region."""

    rates: dict[tuple[Any, ...], dict[str, Amounts]] = defaultdict(dict)
    for price in seed.get("prices", []):
        if "effectiveUntil" in price:
            continue
        line = tuple(price.get(name) for name in LINE_FIELDS)
        for region in price.get("regions") or ["*"]:
            rates[line][region] = tuple(price.get(name) for name in AMOUNT_FIELDS)
    return rates


def _show(amounts: Amounts | None) -> str:
    if amounts is None:
        return "No price"
    token, cached, output, hourly = amounts
    if hourly is not None:
        return f"{hourly:g} per PTU-hour"
    parts = [f"{token:g} in"]
    if cached is not None:
        parts.append(f"{cached:g} cached")
    if output is not None:
        parts.append(f"{output:g} out")
    return ", ".join(parts)


def _move(before: Amounts | None, after: Amounts | None) -> str:
    """The largest move among a price's rates, to spot a slipped unit."""

    if before is None:
        return "New"
    if after is None:
        return "Gone"
    moves = [
        (new - old) / old * 100
        for old, new in zip(before, after, strict=True)
        if old and new is not None
    ]
    largest = max(moves, key=abs, default=0.0)
    return f"{largest:+.1f}%" if largest else "Rates added or removed"


def rate_changes(current: dict[str, Any], rebuilt: dict[str, Any]) -> list[str]:
    """A table row for each line and set of regions whose rate moved."""

    before, after = _rates(current), _rates(rebuilt)
    rows = []
    for line in sorted(
        before.keys() | after.keys(), key=lambda item: [part or "" for part in item]
    ):
        old, new = before.get(line, {}), after.get(line, {})
        moved: dict[tuple[Amounts | None, Amounts | None], list[str]] = defaultdict(list)
        for region in sorted(old.keys() | new.keys()):
            was, now = old.get(region, old.get("*")), new.get(region, new.get("*"))
            if was != now:
                moved[was, now].append(region)
        cloud, publisher, model, version, kind = line
        name = " ".join(part for part in (model, version) if part)
        if model == "*":
            name = f"{publisher}, every model"
        for (was, now), regions in moved.items():
            where = (
                "Every region"
                if regions == ["*"]
                else ", ".join(
                    "every other region" if region == "*" else _code(region) for region in regions
                )
            )
            rows.append(
                f"| {_code(name)} "
                f"| {cloud}, {_code(kind or 'any type')} | {where} | {_show(was)} | {_show(now)} "
                f"| {_move(was, now)} |"
            )
    return rows


def _limited(rows: list[str], limit: int, where: str) -> list[str]:
    if len(rows) <= limit:
        return rows
    return [*rows[:limit], "", f"And {len(rows) - limit} more: see {where}."]


def new_and_gone(before: dict[str, Any], after: dict[str, Any]) -> tuple[list[str], list[str]]:
    def pairs(unread: dict[str, Any]) -> set[tuple[str, str]]:
        return {
            (product, name)
            for product, names in unread.get("products", {}).items()
            for name in names
        }

    def show(items: set[tuple[str, str]]) -> list[str]:
        return [f"- {_code(product)}: {_code(name)}" for product, name in sorted(items)]

    old, new = pairs(before), pairs(after)
    return show(new - old), show(old - new)


def describe(
    *,
    today: date,
    listed: dict[str, list[Row]],
    current: dict[str, Any],
    rebuilt: dict[str, Any],
    notes: list[str],
    unread_before: dict[str, Any],
    unread: dict[str, Any],
) -> str:
    """The pull request's description, in Markdown."""

    rates = rate_changes(current, rebuilt)
    new, gone = new_and_gone(unread_before, unread)
    warnings = [note for note in notes if note.startswith("warning: ")]
    known = {price["id"] for price in current.get("prices", [])}
    retired = [name for name in unlisted(notes) if name not in known]
    entries = differences(current, rebuilt)
    lines = [
        "## What changed and why",
        "",
        f"The Azure Retail Prices API, read on {today.isoformat()}. The **Price catalog refresh** "
        "workflow wrote this description and rewrites it on every run.",
        "",
        f"- Rates that moved: **{len(rates)}**",
        f"- New meters that no definition reads: **{len(new)}**",
        f"- Price entries added or changed, history included: {len(entries)}",
        "",
        "### Rates",
        "",
    ]
    if rates:
        lines += [
            "US dollars per million tokens, or per PTU an hour. The last column is the largest "
            "move among a price's rates.",
            "",
            "| Model | Type | Regions | Before | After | Move |",
            "| --- | --- | --- | --- | --- | --- |",
            *_limited(rates, MAX_RATE_ROWS, "`model_prices.json` in the diff"),
        ]
    else:
        lines.append("No rate moved. Any entries that changed differ only in dates or grouping.")
    lines.append("")
    if warnings or retired:
        lines += ["### Check these", ""]
        lines += [f"- {_code(note.removeprefix('warning: '))}" for note in warnings[:MAX_NOTES]]
        lines += [
            f"- The API no longer lists {_code(name)}. Its last price is kept, with no end date."
            for name in retired[:MAX_NOTES]
        ]
        lines += ["", "The run's log has the complete list.", ""]
    lines += ["### New meters no definition reads", ""]
    if new:
        lines += [
            "MOSAIC doesn't price these. Add a reviewed definition in a separate pull request if "
            "one belongs to a model you use.",
            "",
            *_limited(new, MAX_NEW_METERS, f"`{UNREAD_PATH.name}` in the diff"),
        ]
    else:
        lines.append("None since the last refresh.")
    if gone:
        lines += ["", f"{len(gone)} meters left the list: retired, or now read by a definition."]
    lines += [
        "",
        "<details><summary>Every product, and how many of its meters are read</summary>",
        "",
        "| Product | Meters | Read | Not read |",
        "| --- | --- | --- | --- |",
    ]
    for product, rows in sorted(listed.items()):
        total = len({str(row["meterName"]) for row in rows})
        missing = len(unread["products"].get(product, []))
        lines.append(f"| {_code(product)} | {total} | {total - missing} | {missing} |")
    lines += [
        "",
        "</details>",
        "",
        "## How it was tested",
        "",
        "The run validated the rebuilt prices and package against MOSAIC's own schema. GitHub "
        "doesn't start CI for a branch this workflow pushes. **If CI hasn't run on the latest "
        "commit, close and reopen this pull request to start it.**",
        "",
        "## Checklist",
        "",
        "- [ ] Each rate that moved matches the Azure pricing page.",
        "- [ ] No move looks like a change of unit, such as 1,000 times.",
        "- [ ] CI has run on the latest commit.",
        "",
        "This workflow can't capture screenshots. If these rates or read dates show in them, "
        "regenerate " + ", ".join(f"`{name}`" for name in SCREENSHOTS) + ".",
        "",
        "How to review this: [the walkthrough](https://github.com/microsoft/mosaic-apim/blob/"
        "development/docs/walkthroughs/review-price-refresh.md).",
        "",
    ]
    return "\n".join(lines)


def _load(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else {}


def refresh(
    today: date,
    listed: dict[str, list[Row]],
    *,
    current: dict[str, Any],
    package_before: dict[str, Any],
    unread_before: dict[str, Any],
    allow_large_change: bool = False,
) -> Refresh:
    """Everything a run would write, built and validated. It writes nothing itself."""

    rebuilt, index = build_with_index(today, listed)
    notes = carry_forward(current, rebuilt, index)
    PriceSeed.model_validate(rebuilt)
    check_unlisted(current, notes, allow_large_change)
    # Read dates alone aren't a change, or every week would open a pull request.
    prices_changed = any(
        rebuilt.get(name) != current.get(name) for name in ("prices", "ptuThroughput")
    )
    seed = rebuilt if prices_changed else current
    package = build_package(seed)
    # An import refuses a source read in the future, so the run does too.
    validate_source_dates(CatalogPackage.model_validate(package), today)
    unread = unread_meters(listed)
    return Refresh(
        seed=seed,
        package=package,
        unread=unread,
        prices_changed=prices_changed,
        meters_changed=unread != unread_before,
        package_changed=package != package_before,
        description=describe(
            today=today,
            listed=listed,
            current=current,
            rebuilt=seed,
            notes=notes if prices_changed else [],
            unread_before=unread_before,
            unread=unread,
        ),
        notes=notes,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--description", type=Path, help="Write the pull request description here")
    parser.add_argument(
        "--output", type=Path, help="Append changed=true or changed=false here, for the workflow"
    )
    parser.add_argument(
        "--allow-large-change",
        action="store_true",
        help=f"Accept a read that no longer lists over {MAX_UNLISTED:.0%} of today's prices",
    )
    parser.add_argument("--cache", type=Path, help="Keep the query's results here, and reuse them")
    parser.add_argument(
        "--date", type=date.fromisoformat, help="The day to record as read, UTC today if unset"
    )
    args = parser.parse_args(argv)
    try:
        result = refresh(
            args.date or datetime.now(UTC).date(),
            fetch_service(args.cache),
            current=_load(SEED_PATH),
            package_before=_load(PACKAGE_PATH),
            unread_before=_load(UNREAD_PATH),
            allow_large_change=args.allow_large_change,
        )
    except RetailReadError as exc:
        print(f"Nothing was written. {exc}", file=sys.stderr)
        return 1
    for note in result.notes:
        print(note)
    if result.changed:
        if result.prices_changed:
            write_seed(result.seed)
        write_package(_dump(result.package))
        update_release(_dump(result.package), RELEASE_PATH)
        write_package(_dump(result.unread), UNREAD_PATH)
    if args.description:
        args.description.write_text(result.description, encoding="utf-8", newline="\n")
    if args.output:
        with args.output.open("a", encoding="utf-8", newline="\n") as output:
            output.write(f"changed={'true' if result.changed else 'false'}\n")
    print("Changed: review the diff" if result.changed else "Nothing changed; nothing was written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
