"""The pieces every compiled policy writes its C# with."""

import json
import xml.etree.ElementTree as ET


def _literal(value: str) -> str:
    # C# and JSON share these string escapes. Escape braces as well so APIM cannot expand a
    # named-value reference inside an otherwise correctly quoted C# string.
    return json.dumps(value, ensure_ascii=True).replace("{", r"\u007b").replace("}", r"\u007d")


def _expression(lines: list[str]) -> str:
    # APIM parses multi-statement expressions with Razor, which refuses the whole policy unless
    # every if, else and loop body is a braced block, even a single return.
    return "@{\n" + "\n".join(lines) + "\n}"


def _variable(parent: ET.Element, name: str, value: str) -> None:
    ET.SubElement(parent, "set-variable", {"name": name, "value": value})
