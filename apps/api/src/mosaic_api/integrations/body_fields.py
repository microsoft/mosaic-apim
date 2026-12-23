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

A large body can take the gateway seconds to check, and on 23 December 2026 one valid 10 MB request
was refused as if it were ambiguous. So the walk skips what it doesn't need to read, and a check
that stops partway says so instead of blaming the caller's JSON.

Policy expressions can't share a function, so these return the C# to repeat wherever it's needed.
"""

import json
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence

# No body is only this word, so it can't be mistaken for one.
REFUSE = "refuse"
# How the value of a check that stopped partway starts. No body starts with it either.
UNFINISHED = "unfinished"
UNFINISHED_TRACE_PREFIX = "mosaic-unfinished v=1"
# Where a check can stop: getting the body's text once it's known to be JSON, finding its fields in
# it, deciding what to change, or reading back the body it put together.
READING, WALKING, DECIDING, CONFIRMING = "read", "walk", "decide", "confirm"
# What the caller of a check that stopped is told, in the same formats.
UNFINISHED_BODY = (
    "The gateway couldn't finish checking this request. It isn't a problem with your JSON. Try "
    "again, or send a smaller request."
)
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
    "If the gateway can't finish checking a request, it answers 500 and logs where it stopped.",
)


def literal(value: str) -> str:
    """A C# string literal. C# and JSON share these escapes.

    Braces are escaped as well, so API Management can't take two of them for a named value.
    """

    return json.dumps(value).replace("{", r"\u007b").replace("}", r"\u007d")


# The same escapes in a character literal.
_OPEN, _CLOSE = r"'\u007b'", r"'\u007d'"

# Set before the ``try`` that a check is in, and moved on as it goes, so ``stopped`` can tell.
CHECK_STEP = 'var step = "";'


def at_step(name: str) -> str:
    """A line that says what the check does next, once the body has been read as JSON."""

    return f"step = {literal(name)};"


def stopped() -> str:
    """The ``catch`` of a check. A body that isn't JSON is refused, and anything else is unfinished.

    The value goes to the gateway's log, so no part of the body can be in it. It always has the
    exception's ``HResult``, a number that tells one kind of failure from another. API Management
    doesn't list ``System.Type`` among the types an expression can use, so the kind's name isn't
    safe to ask for. The exception's message is there only while the walk runs. That only searches
    and copies text, and those messages never quote it. JSON.NET's can.
    """

    return (
        f'}} catch (Exception error) {{ return step == "" ? {literal(REFUSE)} : '
        f'{literal(UNFINISHED)} + " step=" + step + " ms=" + '
        '(int)context.Elapsed.TotalMilliseconds + " code=" + error.HResult + '
        f'(step == {literal(WALKING)} ? " reason=" + error.Message : ""); }}'
    )


def is_unfinished(value: str) -> str:
    """A C# test of whether ``value``, a check's result, says the check stopped partway."""

    return f"{value}.StartsWith({literal(UNFINISHED)}, StringComparison.Ordinal)"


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

    An unfinished string or object is refused too.

    It doesn't stop at every character. A string is searched for its end, and anything nested for
    the next character that matters, so a 10 MB image takes a few dozen steps and not 10 million.
    """

    return [
        "var depth = 0; var mark = 0; var colon = 0; var fields = 0; var seen = 0;",
        "var clear = true; string name = null;",
        "var ends = new char[] { '\"', '\\\\' };",
        f"var marks = new char[] {{ '\"', '\\'', '/', '(', ')', '[', ']', {_OPEN}, {_CLOSE} }};",
        f"for (var i = 0; i < {text}.Length; i++) {{",
        f"if (depth > 1) {{ i = {text}.IndexOfAny(marks, i); }}",
        f"if (i < 0) {{ return {literal(REFUSE)}; }}",
        f"var c = {text}[i];",
        "if (c == '\"') {",
        "var from = i + 1;",
        f"i = {text}.IndexOfAny(ends, from);",
        f"while (i >= 0 && {text}[i] == '\\\\') {{",
        f"i = i + 2 < {text}.Length ? {text}.IndexOfAny(ends, i + 2) : -1;",
        "}",
        f"if (i < 0) {{ return {literal(REFUSE)}; }}",
        # Only names are copied, so a long message never is.
        f"if (depth == 1 && colon == 0) {{ name = {text}.Substring(from, i - from); }}",
        # What follows one of these might not be JSON, so the walk goes no further.
        "} else if (c == '\\'' || c == '/' || c == '(' || c == ')') {",
        f"return {literal(REFUSE)};",
        "}",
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
        CHECK_STEP,
        "try {",
        "var body = context.Request.Body.As<JObject>(preserveContent: true);",
        at_step(READING),
        "var text = context.Request.Body.As<string>(preserveContent: true);",
        at_step(WALKING),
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
        at_step(CONFIRMING),
        'var rest = (left > 0 ? "," : "")'
        f" + text.Substring(text.IndexOf({literal('{')}, StringComparison.Ordinal) + 1);",
        f"var built = JObject.Parse({_start(fields)} + rest);",
        f"if ({wrong}) {{ return {literal(REFUSE)}; }}",
        "foreach (var field in body.Properties()) {",
        f"if (built[field.Name] == null) {{ return {literal(REFUSE)}; }}",
        "}",
        "return rest;",
        stopped(),
    ]


def append_rest_of_body(parent: ET.Element, variable: str, fields: Mapping[str, str]) -> None:
    """Work out :func:`rest_of_body` once, into ``variable``."""

    lines = "\n".join(rest_of_body(fields))
    ET.SubElement(parent, "set-variable", {"name": variable, "value": f"@{{\n{lines}\n}}"})


def append_refusal(
    parent: ET.Element, variables: Sequence[str], *, ambiguous: str, unfinished: str
) -> None:
    """Refuse the call when any of ``variables`` says the body can't be edited safely, or checked.

    The first is the caller's to fix, so it's a 400. The second is the gateway's, so it's a 500, and
    a trace says where the check stopped.
    """

    held = [f"((string)context.Variables[{literal(name)}])" for name in variables]
    choose = ET.SubElement(parent, "choose")
    refused = " || ".join(f"{value} == {literal(REFUSE)}" for value in held)
    when = ET.SubElement(choose, "when", {"condition": f"@({refused})"})
    _answer(when, "400", "Bad Request", ambiguous)

    tests = [is_unfinished(value) for value in held]
    when = ET.SubElement(choose, "when", {"condition": f"@({' || '.join(tests)})"})
    said = '""'
    for value, test in zip(reversed(held), reversed(tests), strict=True):
        said = f"({test} ? {value} : {said})"
    append_unfinished_trace(when, said)
    _answer(when, "500", "Internal Server Error", unfinished)


def append_unfinished_trace(parent: ET.Element, value: str) -> None:
    """Record where a check stopped. ``value`` is C# for the result that says so."""

    trace = ET.SubElement(parent, "trace", {"source": "mosaic", "severity": "error"})
    ET.SubElement(trace, "message").text = f'@("{UNFINISHED_TRACE_PREFIX} " + {value})'


def _answer(parent: ET.Element, code: str, reason: str, body: str) -> None:
    response = ET.SubElement(parent, "return-response")
    ET.SubElement(response, "set-status", {"code": code, "reason": reason})
    header = ET.SubElement(
        response, "set-header", {"name": "Content-Type", "exists-action": "override"}
    )
    ET.SubElement(header, "value").text = "application/json"
    ET.SubElement(response, "set-body").text = body


def append_body(parent: ET.Element, variable: str, fields: Mapping[str, str]) -> None:
    """Send MOSAIC's own ``fields``, then the caller's text that ``variable`` holds."""

    ET.SubElement(parent, "set-body").text = (
        f"@({_start(fields)} + (string)context.Variables[{literal(variable)}])"
    )
