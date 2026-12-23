"""Setting one top-level field of a caller's JSON body, and nothing else in it.

MOSAIC forwards a request body as it was sent (ADR 0012), except for the few fields it has to set:
a pool member's ``model``, ``inference_geo`` for US-only processing, and
``stream_options.include_usage`` (``stream_usage``). This is the only place it works out how.

The field is changed in the caller's own text. The body is also read as JSON, to decide and to
check, but never written back from it: JSON.NET reads a message that is only a timestamp as a date
and can write it in another form, and it changes numbers, spacing and repeated names too. The
provider would then get a prompt the caller didn't send.

A body two servers could read differently is refused rather than edited. JSON.NET accepts more than
strict JSON does, and keeps the last of two fields with one name. A server that keeps the first
could then use a value the gateway never checked. :func:`walk_fields` says what's refused.

Policy expressions can't share a function, so these return the C# to repeat wherever it's needed.
"""

import json
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence

# No body is only this word, so it can't be mistaken for one.
REFUSE = "refuse"
# What a refused caller is told. Each API wraps it in its own error format.
AMBIGUOUS_BODY = (
    "The gateway couldn't be sure how to read this request. Send strict JSON, without comments or "
    "single quotes, and write each top-level field's name once, in its usual case and without "
    "escapes."
)
# What a review says about every rule that sets a field this way.
BODY_DETAILS = (
    "Every other character of the body is forwarded as the caller sent it.",
    "A request is refused with 400 when its body names a top-level field twice, or has comments or "
    "single quotes, because the provider could read it differently from the gateway.",
)

_READ_BODY = (
    "var body = context.Request.Body.As<JObject>(preserveContent: true);",
    "var text = context.Request.Body.As<string>(preserveContent: true);",
)


def literal(value: str) -> str:
    """A C# string literal. C# and JSON share these escapes.

    Braces are escaped as well, so API Management can't take two of them for a named value.
    """

    return json.dumps(value).replace("{", r"\u007b").replace("}", r"\u007d")


# The same escapes in a character literal.
_OPEN, _CLOSE = r"'\u007b'", r"'\u007d'"


def walk_fields(text: str, count: str, found: Sequence[str]) -> list[str]:
    """Lines that find the field named ``wanted`` in an object's own text, or refuse the call.

    ``text`` and ``count`` are C# expressions for the text and for how many fields JSON.NET read in
    it. ``found`` runs where the field ends. There, ``mark`` is the ``{`` or comma before the field,
    ``colon`` is its colon, and ``i`` is the comma or ``}`` after it. ``seen`` then says whether the
    object has the field.

    The call is refused when the object has:

    - two fields with one name, which JSON.NET counts as one;
    - a name written with an escape, or without double quotes;
    - a name that differs from ``wanted`` only in case;
    - a single quote, a comment or a parenthesis outside a string, at any depth. JSON.NET accepts
      all three, and they could make it and this walk disagree about where a field ends.

    An unfinished string runs past the end and throws, so the caller needs a ``catch``.
    """

    return [
        "var depth = 0; var mark = 0; var colon = 0; var fields = 0; var seen = 0;",
        "var clear = true; string name = null;",
        f"for (var i = 0; i < {text}.Length; i++) {{",
        f"var c = {text}[i];",
        "if (c == '\"') {",
        "var from = i + 1;",
        "i++;",
        f"while ({text}[i] != '\"') {{ i = i + ({text}[i] == '\\\\' ? 2 : 1); }}",
        # Only names are copied, so a long message never is.
        f"if (depth == 1 && colon == 0) {{ name = {text}.Substring(from, i - from); }}",
        "} else if (c == '\\'' || c == '/' || c == '(' || c == ')') { clear = false; }",
        "else if (depth == 1 && c == ':' && colon == 0) { colon = i; }",
        f"else if (depth == 1 && (c == ',' || c == {_CLOSE})) {{",
        "if (colon > 0) {",
        "fields++;",
        "if (name == null || name.IndexOf('\\\\') >= 0) { clear = false; }",
        "if (name != wanted && String.Equals(name, wanted, StringComparison.OrdinalIgnoreCase)) {",
        "clear = false;",
        "}",
        "if (name == wanted) {",
        "seen++;",
        *found,
        "} }",
        "mark = i; name = null; colon = 0;",
        f"if (c == {_CLOSE}) {{ depth--; }}",
        f"}} else if (c == {_OPEN} || c == '[') {{",
        "if (depth == 0) { mark = i; }",
        "depth++;",
        f"}} else if (c == {_CLOSE} || c == ']') {{ depth--; }}",
        "}",
        f"if (!clear || fields != {count}) {{ return {literal(REFUSE)}; }}",
    ]


def _names(fields: Mapping[str, str]) -> str:
    return f"new string[] {{ {', '.join(literal(name) for name in fields)} }}"


def _start(fields: Mapping[str, str]) -> str:
    """A C# string that opens a body with MOSAIC's own fields."""

    return literal(
        "{" + ",".join(f"{json.dumps(name)}:{json.dumps(value)}" for name, value in fields.items())
    )


def rest_of_body(fields: Mapping[str, str]) -> list[str]:
    """Lines of an expression that gives what follows MOSAIC's own ``fields`` in the body to send.

    That's the caller's own text without its values for those fields, from the comma that joins the
    two to the end. It's ``refuse`` when the caller's body can't be edited safely. The body to send
    is put together and read back here, so what :func:`append_body` sends has been checked.
    """

    wrong = " || ".join(
        [
            f"built.Count != left + {len(fields)}",
            *(f"(string)built[{literal(name)}] != {literal(fields[name])}" for name in fields),
        ]
    )
    return [
        "try {",
        *_READ_BODY,
        "var left = body.Count;",
        f"foreach (var wanted in {_names(fields)}) {{",
        "var cutAt = 0; var cutTo = 0;",
        *walk_fields(
            "text",
            "left",
            [
                # One comma goes with the field: the one after it or, for the last, the one before.
                f"cutAt = c == {_CLOSE} && text[mark] == ',' ? mark : mark + 1;",
                "cutTo = c == ',' ? i + 1 : i;",
            ],
        ),
        "left = left - seen;",
        "text = seen == 0 ? text : text.Substring(0, cutAt) + text.Substring(cutTo);",
        "}",
        'var rest = (left > 0 ? "," : "")'
        f" + text.Substring(text.IndexOf({literal('{')}, StringComparison.Ordinal) + 1);",
        f"var built = JObject.Parse({_start(fields)} + rest);",
        f"if ({wrong}) {{ return {literal(REFUSE)}; }}",
        "foreach (var field in body.Properties()) {",
        f"if (built[field.Name] == null) {{ return {literal(REFUSE)}; }}",
        "}",
        "return rest;",
        f"}} catch {{ return {literal(REFUSE)}; }}",
    ]


def append_rest_of_body(parent: ET.Element, variable: str, fields: Mapping[str, str]) -> None:
    """Work out :func:`rest_of_body` once, into ``variable``."""

    lines = "\n".join(rest_of_body(fields))
    ET.SubElement(parent, "set-variable", {"name": variable, "value": f"@{{\n{lines}\n}}"})


def append_refusal(parent: ET.Element, variables: Sequence[str], response_body: str) -> None:
    """Answer 400 when any of ``variables`` says the caller's body can't be edited safely."""

    refused = " || ".join(
        f"(string)context.Variables[{literal(name)}] == {literal(REFUSE)}" for name in variables
    )
    when = ET.SubElement(
        ET.SubElement(parent, "choose"), "when", {"condition": f"@({refused})"}
    )
    response = ET.SubElement(when, "return-response")
    ET.SubElement(response, "set-status", {"code": "400", "reason": "Bad Request"})
    header = ET.SubElement(
        response, "set-header", {"name": "Content-Type", "exists-action": "override"}
    )
    ET.SubElement(header, "value").text = "application/json"
    ET.SubElement(response, "set-body").text = response_body


def append_body(parent: ET.Element, variable: str, fields: Mapping[str, str]) -> None:
    """Send MOSAIC's own ``fields``, then the caller's text that ``variable`` holds."""

    ET.SubElement(parent, "set-body").text = (
        f"@({_start(fields)} + (string)context.Variables[{literal(variable)}])"
    )
