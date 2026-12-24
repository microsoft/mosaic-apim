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

A policy that only decides from the body has the same problem: it would check one of two fields and
forward both. :func:`repeated_names` refuses such a body before anything in the policy reads it.

A large body can take the gateway seconds to check, and on 23 December 2026 one valid 10 MB request
was refused as if it were ambiguous. So the walk skips what it doesn't need to read, and a check
that stops partway says so instead of blaming the caller's JSON.

Policy expressions can't share a function, so these return the C# to repeat wherever it's needed.
"""

import json
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence

from mosaic_api.domain import PolicyFacet, PolicyFacetKind, PolicySection
from mosaic_api.integrations.generative_protocols import CASE_VARIANTS

# No body is only this word, so it can't be mistaken for one.
REFUSE = "refuse"
# How the value of a check that stopped partway starts. No body starts with it either.
UNFINISHED = "unfinished"
UNFINISHED_TRACE_PREFIX = "mosaic-unfinished v=1"
# Where a check can stop: getting the body's text once it's known to be JSON, finding its fields in
# it, deciding what to change, or reading back the body it put together.
READING, WALKING, DECIDING, CONFIRMING = "read", "walk", "decide", "confirm"
# The check for a repeated name gets the body's text the same way, and then searches it.
SCANNING = "names"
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

# Whether the caller's body names a field twice: ``CLEAR``, ``REFUSE``, ``TOO_DEEP``, or where the
# check stopped.
SCAN_VARIABLE = "mosaic-body-check"
CLEAR = "clear"
TOO_DEEP = "deep"
# How many objects and lists can be open at once. It's JSON.NET's own default, so what passes can be
# read by every later step. Those take a body they can't read for another problem.
DEEPEST = 64
TOO_DEEP_BODY = (
    f"This request's JSON is more than {DEEPEST} levels deep. The gateway accepts at most "
    f"{DEEPEST} objects and lists inside each other."
)
REPEATED_NAMES = (
    "The gateway couldn't be sure how to read this request. Send strict JSON, without comments or "
    "single quotes, and name each field only once in an object."
)
# What a review says about every policy that decides from the body.
SCAN_SUMMARY = "Refuses a request whose body names a field twice in one object."
SCAN_DETAILS = (
    "The gateway reads the last of two fields with one name, but forwards both. The provider could "
    "read the first, which the gateway never checked.",
    "It answers 400. It also refuses comments, single quotes and names without quotes, and JSON "
    f"more than {DEEPEST} levels deep.",
    "At the top level, two names that differ only in case count as one. The check changes nothing "
    "in the body.",
    BODY_DETAILS[-1],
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


def stopped(searching: str = WALKING) -> str:
    """The ``catch`` of a check. A body that isn't JSON is refused, and anything else is unfinished.

    The value goes to the gateway's log, so no part of the body can be in it. It always has the
    exception's ``HResult``, a number that tells one kind of failure from another. API Management
    doesn't list ``System.Type`` among the types an expression can use, so the kind's name isn't
    safe to ask for. The exception's message is there only while the check is ``searching``. That
    only searches and copies text, and those messages never quote it. JSON.NET's can.
    """

    return (
        f'}} catch (Exception error) {{ return step == "" ? {literal(REFUSE)} : '
        f'{literal(UNFINISHED)} + " step=" + step + " ms=" + '
        '(int)context.Elapsed.TotalMilliseconds + " code=" + error.HResult + '
        f'(step == {literal(searching)} ? " reason=" + error.Message : ""); }}'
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


def repeated_names() -> list[str]:
    """Lines of an expression that says whether any object in the body names a field twice.

    It goes through the caller's text once, forwards, and keeps the names of the objects that are
    open. Like :func:`walk_fields` it searches for the next character that matters.
    Names are compared as JSON.NET reads them, so an escaped name equals the same name written
    plainly. At the top level names that differ only in case are the same too. Below it they aren't,
    because a tool's schema can have both ``id`` and ``ID``.

    It also refuses what could make it and JSON.NET disagree about where a name is:

    - a comment, a single quote, a parenthesis or a name without quotes, outside a string;
    - an unfinished string, brackets that don't match, or anything after the body ends;
    - half of a surrogate pair, written as an escape in a name. JSON.NET reads another character.

    Objects and lists nested deeper than ``DEEPEST`` get an answer of their own, ``TOO_DEEP``.

    A call with no body is clear, so the policy's own checks answer it. So is loose JSON that
    changes no name, such as a comma after the last field.
    """

    refuse = f"{{ return {literal(REFUSE)}; }}"
    # Two letters that some servers take for another case of ``s`` and ``k``, and .NET doesn't.
    folded = "".join(
        f".Replace({literal(letter)}, {literal(plain)})" for letter, plain in CASE_VARIANTS.items()
    )
    return [
        # Never empty, because nothing here reads the body as JSON: whatever stops it is unfinished.
        f"var step = {literal(READING)};",
        "try {",
        f"if (context.Request.Body == null) {{ return {literal(CLEAR)}; }}",
        "var text = context.Request.Body.As<string>(preserveContent: true);",
        at_step(SCANNING),
        f"if (String.IsNullOrEmpty(text)) {{ return {literal(CLEAR)}; }}",
        # The names each open object has so far, or null for a list.
        "var open = new Stack<HashSet<string>>();",
        "var expect = false; var ended = false;",
        "var ends = new char[] { '\"', '\\\\' };",
        "var marks = new char[] { '\"', '\\'', '/', '(', ')', '[', ']', "
        f"{_OPEN}, {_CLOSE}, ':', ',' }};",
        f"var inList = new char[] {{ '\"', '\\'', '/', '(', ')', '[', ']', {_OPEN}, {_CLOSE} }};",
        "for (var i = 0; i < text.Length; i++) {",
        "if (ended) {",
        f"return String.IsNullOrWhiteSpace(text.Substring(i)) ? {literal(CLEAR)} : "
        f"{literal(REFUSE)};",
        "}",
        # Nothing else says where a name is. In a list a comma doesn't either, so a long list of
        # numbers is one search.
        "i = text.IndexOfAny(open.Count > 0 && open.Peek() == null ? inList : marks, i);",
        f"if (i < 0) {refuse}",
        "var c = text[i];",
        "if (c == '\"') {",
        "var from = i + 1;",
        "i = text.IndexOfAny(ends, from);",
        "while (i >= 0 && text[i] == '\\\\') {",
        "i = i + 2 < text.Length ? text.IndexOfAny(ends, i + 2) : -1;",
        "}",
        f"if (i < 0) {refuse}",
        "if (expect) {",
        "expect = false;",
        "var name = text.Substring(from, i - from);",
        "if (name.IndexOf('\\\\') >= 0) {",
        *_unescaped(refuse),
        "}",
        f"if (!open.Peek().Add(open.Count == 1 ? name{folded} : name)) {refuse}",
        "}",
        f"}} else if (c == '\\'' || c == '/' || c == '(' || c == ')') {refuse}",
        f"else if (c == ':') {{ if (expect) {refuse} }}",
        "else if (c == ',') {",
        f"if (open.Count == 0) {refuse}",
        "expect = open.Peek() != null;",
        f"}} else if (c == {_OPEN} || c == '[') {{",
        f"if (open.Count >= {DEEPEST}) {{ return {literal(TOO_DEEP)}; }}",
        "open.Push(c == '[' ? null : new HashSet<string>(",
        "open.Count == 0 ? StringComparer.OrdinalIgnoreCase : StringComparer.Ordinal));",
        "expect = c != '[';",
        # A closing bracket, which has to match the one that's open.
        "} else {",
        f"if (open.Count == 0 || (open.Peek() == null) != (c == ']')) {refuse}",
        "open.Pop();",
        "expect = false; ended = open.Count == 0;",
        "}",
        "}",
        f"return ended ? {literal(CLEAR)} : {literal(REFUSE)};",
        stopped(SCANNING),
    ]


# The letters that can follow a backslash in a name, and what each then stands for.
_ESCAPED, _MEANT = "\"\\/'bfnrt", "\"\\/'\b\f\n\r\t"


def _unescaped(refuse: str) -> list[str]:
    """Lines that replace ``name`` with what its escapes stand for, or refuse the call."""

    return [
        "var letters = new char[name.Length]; var size = 0; var half = false;",
        "for (var k = 0; k < name.Length; k++) {",
        "var letter = name[k]; var first = false; var second = false;",
        "if (letter == '\\\\') {",
        "k++;",
        f"if (k >= name.Length) {refuse}",
        "if (name[k] == 'u') {",
        f"if (k + 4 >= name.Length) {refuse}",
        "var code = 0;",
        "for (var h = 1; h <= 4; h++) {",
        "var digit = \"0123456789ABCDEFabcdef\".IndexOf(name[k + h]);",
        f"if (digit < 0) {refuse}",
        "code = code * 16 + (digit > 15 ? digit - 6 : digit);",
        "}",
        "k = k + 4;",
        "letter = (char)code;",
        "first = code >= 0xD800 && code <= 0xDBFF; second = code >= 0xDC00 && code <= 0xDFFF;",
        "} else {",
        f"var at = {literal(_ESCAPED)}.IndexOf(name[k]);",
        f"if (at < 0) {refuse}",
        f"letter = {literal(_MEANT)}[at];",
        "} }",
        # The second half of a pair comes straight after the first, and never without it.
        f"if (second != half) {refuse}",
        "half = first;",
        "letters[size] = letter; size++;",
        "}",
        f"if (half) {refuse}",
        "name = new String(letters, 0, size);",
    ]


def scan_result() -> str:
    """C# for what the check gave."""

    return f"(string)context.Variables[{literal(SCAN_VARIABLE)}]"


def scan_refused() -> str:
    """A condition: the body can be read two ways, which is the caller's to fix."""

    return f"@({scan_result()} == {literal(REFUSE)})"


def scan_too_deep() -> str:
    """A condition: the body goes deeper than the gateway reads, which is the caller's to fix."""

    return f"@({scan_result()} == {literal(TOO_DEEP)})"


def scan_unfinished() -> str:
    """A condition for after those two. Anything but ``CLEAR`` counts, so nothing slips by."""

    return f"@({scan_result()} != {literal(CLEAR)})"


def append_scan(parent: ET.Element) -> None:
    """Work out :func:`repeated_names` once. The caller adds the refusals after it."""

    lines = "\n".join(repeated_names())
    ET.SubElement(parent, "set-variable", {"name": SCAN_VARIABLE, "value": f"@{{\n{lines}\n}}"})


def append_scan_refusals(
    parent: ET.Element, *, refused: str, too_deep: str, unfinished: str
) -> None:
    """Answer 400 for a body the check refused, and 500 with a trace when the check stopped."""

    choose = ET.SubElement(parent, "choose")
    for condition, said in ((scan_refused(), refused), (scan_too_deep(), too_deep)):
        when = ET.SubElement(choose, "when", {"condition": condition})
        _answer(when, "400", "Bad Request", said)
    when = ET.SubElement(choose, "when", {"condition": scan_unfinished()})
    append_unfinished_trace(when, scan_result())
    _answer(when, "500", "Internal Server Error", unfinished)


def scans_body(document: ET.Element) -> bool:
    return any(step.get("name") == SCAN_VARIABLE for step in document.iter("set-variable"))


def scan_facet(section: PolicySection) -> PolicyFacet:
    return PolicyFacet(
        kind=PolicyFacetKind.TRANSFORMATION,
        element="choose",
        section=section,
        summary=SCAN_SUMMARY,
        details=list(SCAN_DETAILS),
        managed_by_mosaic=True,
    )
