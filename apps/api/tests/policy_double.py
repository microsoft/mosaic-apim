"""Runs a compiled access policy, so a test can call it instead of reading its text.

An in-process stand-in for the part of API Management that decides who a call belongs to: the
fragment's elements up to its attribution trace, and the C# subset its expressions use. Anything
outside that subset raises, so a policy that starts using more fails here rather than being
skipped. It isn't a gateway: token validation is assumed to pass, and limits aren't counted.

JSON is held as JSON.NET holds it, including its habit of reading a timestamp as a date: writing a
body back with ``ToString`` can change what a caller wrote (:func:`json_net_text`).
"""

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

from apim_double import _csharp_tokens, expression_error

Scope = dict[str, Any]
Node = Callable[[Scope], Any]
_TYPES = {"string", "bool", "int", "char", "decimal", "Jwt"}
_JSON_TYPES: dict[str, type] = {"JObject": dict, "JArray": list}
_IGNORE_CASE = "OrdinalIgnoreCase"
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f"}


class _Return(Exception):
    def __init__(self, value: Any) -> None:
        self.value = value


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


@dataclass
class Jwt:
    Claims: dict[str, list[str]]


@dataclass
class _Named:
    """A bag of members, for ``context``, ``context.Request`` and static types."""

    members: dict[str, Any]


def _ordinal(text: str) -> str:
    """Text as ``OrdinalIgnoreCase`` compares it: one character at a time, so "ß" isn't "ss"."""

    return "".join(upper if len(upper := letter.upper()) == 1 else letter for letter in text)


_TIMESTAMP = re.compile(
    r"(\d{4}-\d\d-\d\dT)(\d\d)(:\d\d:\d\d)(?:\.(\d{1,7}))?(Z|[+-]\d\d(?::?\d\d)?)?"
)


def _moment(text: str) -> tuple[datetime, str | None, str | None] | None:
    """The time, fraction and zone of a string JSON.NET reads as a date, or nothing."""

    found = _TIMESTAMP.fullmatch(text)
    if found is None:
        return None
    day, hour, rest, fraction, zone = found.groups()
    try:
        # Midnight can be written as hour 24 of the day before.
        moment = datetime.fromisoformat(day + ("00" if hour == "24" else hour) + rest)
    except ValueError:
        return None
    return moment + timedelta(days=hour == "24"), fraction, zone


def json_net_text(text: str) -> str:
    """What a string is once JSON.NET has read it and written it back, on a gateway set to UTC.

    A string that is only a timestamp becomes a date. Written back, it loses its fraction's trailing
    zeros, and one with an offset is given in the gateway's own zone. Compared with JSON.NET 13 on
    22 December 2026. Its older ``/Date(0)/`` form isn't modelled.
    """

    found = _moment(text)
    if found is None:
        return text
    moment, fraction, zone = found
    if zone not in {None, "Z"}:
        minutes = int(zone[1:3]) * 60 + int(zone[3:].lstrip(":") or 0)
        offset = timedelta(minutes=-minutes if zone[0] == "-" else minutes)
        moment = moment.replace(tzinfo=timezone(offset)).astimezone(UTC).replace(tzinfo=None)
        zone = "+00:00"
    digits = (fraction or "").rstrip("0")
    return moment.isoformat() + (f".{digits}" if digits else "") + (zone or "")


_LOOSE_JSON = re.compile(
    r"""("(?:[^"\\]|\\.)*")|'([^'\\]*)'|/\*.*?\*/|//[^\n]*|([A-Za-z_]\w*)(?=\s*:)""", re.DOTALL
)


def json_net_object(text: str, *, first: bool = False) -> dict[str, Any]:
    """An object as JSON.NET reads it, which is more loosely than the JSON standard allows.

    It accepts single quotes, names without quotes, and comments, reads an escaped name as the name
    it spells, and keeps the last of two members with one name. With ``first``, anything after the
    object is ignored.
    """

    def strict(found: re.Match[str]) -> str:
        quoted, single, bare = found.groups()
        if quoted is not None:
            return quoted
        return "" if single is None and bare is None else json.dumps(single or bare or "")

    loose = _LOOSE_JSON.sub(strict, text)
    value = json.JSONDecoder().raw_decode(loose.lstrip())[0] if first else json.loads(loose)
    if not isinstance(value, dict):
        raise ValueError("JObject reads only an object")
    return value


@dataclass
class _Json:
    """A JSON value, as the policies read one through ``JObject`` and ``JToken``."""

    value: Any

    @classmethod
    def parse_object(cls, text: str) -> "_Json":
        return cls(json_net_object(text))

    @property
    def kind(self) -> str:
        if isinstance(self.value, str) and _moment(self.value):
            return "Date"
        kinds = {
            type(None): "Null", bool: "Boolean", dict: "Object", list: "Array", str: "String",
            int: "Integer", float: "Float",
        }
        return kinds[type(self.value)]

    def __getitem__(self, name: str) -> "_Json | None":
        if not isinstance(self.value, dict):
            raise TypeError(f"{self.kind} has no member {name!r}")
        return _Json(self.value[name]) if name in self.value else None

    def __iter__(self) -> "Iterator[_Json]":
        if not isinstance(self.value, list):
            raise TypeError(f"Only an array's items are modelled, not those of {self.kind}")
        return (_Json(item) for item in self.value)

    def properties(self) -> list[_Named]:
        return [_Named({"Name": name}) for name in self.value]

    def written(self) -> str:
        def changed(value: Any) -> Any:
            if isinstance(value, dict):
                return {name: changed(item) for name, item in value.items()}
            if isinstance(value, list):
                return [changed(item) for item in value]
            return json_net_text(value) if isinstance(value, str) else value

        return json.dumps(changed(self.value), indent=2, ensure_ascii=False)


@dataclass
class _Body:
    text: str


class _Names:
    """A ``HashSet<string>``, whose ``Add`` says whether the name is new."""

    def __init__(self, how: str = "Ordinal") -> None:
        self._how = how
        self._held: set[str] = set()

    def add(self, name: str) -> bool:
        name = _ordinal(name) if self._how == _IGNORE_CASE else name
        new = name not in self._held
        self._held.add(name)
        return new


class _Stack(list[Any]):
    pass


def _text(letters: Sequence[str]) -> str:
    """Characters as one string. C# holds one outside the basic plane as two, and Python as one."""

    joined = "".join(letters)
    return joined.encode("utf-16", "surrogatepass").decode("utf-16", "surrogatepass")


def _same(left: str | None, right: str | None, how: str = "Ordinal") -> bool:
    if left is None or right is None:
        return left is right
    return _ordinal(left) == _ordinal(right) if how == _IGNORE_CASE else left == right


def _index_of(text: str, wanted: str, how: str = "Ordinal") -> int:
    return text.casefold().find(wanted.casefold()) if how == _IGNORE_CASE else text.find(wanted)


def _index_of_any(text: str, wanted: Sequence[str], start: int = 0) -> int:
    if start > len(text):
        raise ValueError("Specified argument was out of the range of valid values.")
    found = re.compile(f"[{re.escape(''.join(wanted))}]").search(text, start)
    return -1 if found is None else found.start()


def _starts(text: str, wanted: str, how: str = "Ordinal") -> bool:
    return _index_of(text, wanted, how) == 0


_STRING: dict[str, Callable[..., Any]] = {
    "Split": lambda text, by: text.split(by),
    "Contains": lambda text, wanted: wanted in text,
    "StartsWith": _starts,
    "IndexOf": _index_of,
    "IndexOfAny": _index_of_any,
    "Substring": lambda text, start, size=None: (
        text[start:] if size is None else text[start : start + size]
    ),
    "Trim": lambda text: text.strip(),
    "ToLowerInvariant": lambda text: text.lower(),
    "Replace": lambda text, old, new: text.replace(old, new),
}
_LIST: dict[str, Callable[..., Any]] = {
    "Contains": lambda items, wanted: wanted in items,
    "Any": lambda items, test: any(_truth(test(item)) for item in items),
}
_DICT: dict[str, Callable[..., Any]] = {
    "ContainsKey": lambda items, key: key in items,
    "GetValueOrDefault": lambda items, key, default="": _first(items, key, default),
}
_STACK: dict[str, Callable[..., Any]] = {
    "Push": lambda items, item: items.append(item),
    "Pop": lambda items: items.pop(),
    "Peek": lambda items: items[-1],
}


def _first(items: Mapping[str, Any], key: str, default: str | int) -> Any:
    value = items[key] if key in items else default
    return value if isinstance(value, str | int) else ",".join(value)


# The generic calls the policies make, written without their type arguments.
_GENERIC = {
    "GetValueOrDefault<string>": "GetValueOrDefault",
    "GetValueOrDefault<int>": "GetValueOrDefault",
    "As<JObject>(preserveContent: true)": "AsJObject()",
    "As<string>(preserveContent: true)": "AsText()",
}
_HASH = _Named(
    {"Create": lambda: _Named({"ComputeHash": lambda data: hashlib.sha256(data).digest()})}
)
_STATICS: Scope = {
    "String": _Named(
        {
            "Equals": _same,
            "IsNullOrEmpty": lambda text: not text,
            "IsNullOrWhiteSpace": lambda text: text is None or not text.strip(),
            "Join": lambda by, items: by.join(items),
        }
    ),
    "StringComparison": _Named({"Ordinal": "Ordinal", _IGNORE_CASE: _IGNORE_CASE}),
    "StringComparer": _Named({"Ordinal": "Ordinal", _IGNORE_CASE: _IGNORE_CASE}),
    "Char": _Named({"IsWhiteSpace": str.isspace}),
    "JObject": _Named({"Parse": _Json.parse_object}),
    "JTokenType": _Named(
        {
            kind: kind
            for kind in ("Null", "Boolean", "Object", "Array", "String", "Date", "Integer")
        }
    ),
    "BitConverter": _Named({"ToString": lambda data: data.hex("-").upper()}),
    "System": _Named(
        {
            "Text": _Named(
                {
                    "RegularExpressions": _Named(
                        {
                            "Regex": _Named(
                                {
                                    "IsMatch": lambda s, p: re.search(p, s) is not None,
                                    "Replace": lambda s, p, by: re.sub(p, lambda _: by, s),
                                }
                            )
                        }
                    ),
                    "Encoding": _Named({"UTF8": _Named({"GetBytes": lambda s: s.encode()})}),
                }
            ),
            "Security": _Named({"Cryptography": _Named({"SHA256": _HASH})}),
        }
    ),
}


def _member(target: Any, name: str) -> Any:
    if isinstance(target, _Named):
        return target.members[name]
    if isinstance(target, Jwt):
        return getattr(target, name)
    if isinstance(target, _Body):
        # Not documented. A Developer tier gateway showed it on 24 December 2026, in run 22180776 of
        # ``verify_bedrock_request.py``: a byte-order mark is dropped, and as an object the body is
        # its first one, whatever comes after that.
        text = target.text.removeprefix("\ufeff")
        return {
            "AsJObject": lambda: _Json(json_net_object(text, first=True)),
            "AsText": lambda: text,
        }[name]
    if isinstance(target, _Json):
        if name == "Count":
            return len(target.value)
        return {
            "Type": target.kind,
            "HasValues": bool(target.value),
            "ToString": target.written,
            "Properties": target.properties,
            "Any": lambda test: _LIST["Any"](target, test),
        }[name]
    if name == "Length" or (name == "Count" and isinstance(target, _Stack)):
        return len(target)
    if isinstance(target, _Names):
        return {"Add": target.add}[name]
    if name == "ToString":
        return lambda: str(target)
    methods = {str: _STRING, list: _LIST, dict: _DICT, _Headers: _DICT, _Stack: _STACK}[
        type(target)
    ]
    return lambda *args: methods[name](target, *args)


class _Headers(dict[str, list[str]]):
    """Request headers, whose names API Management compares without case."""

    def __init__(self, values: Mapping[str, str | Sequence[str]]) -> None:
        super().__init__(
            {
                name.lower(): [value] if isinstance(value, str) else list(value)
                for name, value in values.items()
            }
        )

    def __contains__(self, name: object) -> bool:
        return super().__contains__(str(name).lower())

    def __getitem__(self, name: str) -> list[str]:
        return super().__getitem__(name.lower())


def _truth(value: Any) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"A condition must be a bool, not {value!r}")
    return value


def _added(left: Any, right: Any) -> Any:
    if isinstance(left, int) and isinstance(right, int):
        return left + right
    if isinstance(left, str) and type(right) is int:
        # C# writes a number after text as text.
        right = str(right)
    return ("" if left is None else left) + ("" if right is None else right)


def _cast(value: Any) -> Any:
    return value.value if isinstance(value, _Json) else value


def _is(value: Any, kind: str) -> bool:
    """Whether a value is a ``Jwt``, or JSON that JSON.NET holds as a ``JObject`` or ``JArray``."""

    if kind == "Jwt":
        return isinstance(value, Jwt)
    return isinstance(value, _Json) and isinstance(value.value, _JSON_TYPES[kind])


def _json_cast(value: Any, kind: str) -> Any:
    if value is not None and not _is(value, kind):
        raise TypeError(f"{value!r} isn't a {kind}")
    return value


def _joined(left: Node, right: Node, do: Callable[..., Any]) -> Node:
    """An operator over two operands, which it evaluates itself so ``&&`` can skip the second."""

    return lambda scope: do(lambda: left(scope), lambda: right(scope))


def _read(target: Node, name: str) -> Node:
    return lambda scope: _member(target(scope), name)


def _called(target: Node, arguments: Sequence[Node]) -> Node:
    return lambda scope: target(scope)(*(argument(scope) for argument in arguments))


_COMPARISONS: tuple[tuple[tuple[str, ...], Callable[..., Any]], ...] = (
    ((">", "="), lambda a, b: a() >= b()),
    (("<", "="), lambda a, b: a() <= b()),
    ((">",), lambda a, b: a() > b()),
    (("<",), lambda a, b: a() < b()),
)


class _Parser:
    def __init__(self, code: str) -> None:
        self._tokens = _csharp_tokens(code)
        self._at = 0

    def _peek(self, ahead: int = 0) -> str:
        index = self._at + ahead
        return self._tokens[index] if index < len(self._tokens) else ""

    def _next(self) -> str:
        self._at += 1
        return self._tokens[self._at - 1]

    def _take(self, *tokens: str) -> bool:
        """Accept an operator, which the tokenizer splits into characters."""

        for offset, token in enumerate(tokens):
            if self._peek(offset) != token:
                return False
        self._at += len(tokens)
        return True

    def _need(self, token: str) -> None:
        if not self._take(token):
            raise SyntaxError(f"Expected {token!r}, found {self._tokens[self._at :][:8]}")

    # -- statements --

    def block(self) -> Node:
        self._need("{")
        body: list[Node] = []
        while not self._take("}"):
            body.append(self._statement())

        def run(scope: Scope) -> None:
            for statement in body:
                statement(scope)

        return run

    def _statement(self) -> Node:
        if self._peek() == "{":
            return self.block()
        if self._take("if"):
            self._need("(")
            test = self.expression()
            self._need(")")
            then = self.block()
            other: Node | None = None
            if self._take("else"):
                other = self._statement() if self._peek() == "if" else self.block()

            def branch(scope: Scope) -> None:
                if _truth(test(scope)):
                    then(scope)
                elif other is not None:
                    other(scope)

            return branch
        if self._take("foreach"):
            self._need("(")
            self._need("var")
            name = self._next()
            self._need("in")
            items = self.expression()
            self._need(")")
            body = self.block()

            def loop(scope: Scope) -> None:
                for item in items(scope):
                    scope[name] = item
                    try:
                        body(scope)
                    except _Continue:
                        continue
                    except _Break:
                        break

            return loop
        if self._take("for"):
            self._need("(")
            first = self._assignment()
            self._need(";")
            going = self.expression()
            self._need(";")
            advance = self._assignment()
            self._need(")")
            return self._repeated(first, going, advance, self.block())
        if self._take("while"):
            self._need("(")
            going = self.expression()
            self._need(")")
            return self._repeated(None, going, None, self.block())
        if self._take("try"):
            attempt = self.block()
            self._need("catch")
            error: str | None = None
            if self._take("("):
                self._need("Exception")
                error = self._next()
                self._need(")")
            recover = self.block()

            def guarded(scope: Scope) -> None:
                try:
                    attempt(scope)
                except (_Return, _Break, _Continue):
                    raise
                except Exception as raised:
                    if error is not None:
                        # Every exception has the number .NET gives one with no number of its own.
                        scope[error] = _Named({"Message": str(raised), "HResult": -2146233088})
                    recover(scope)

            return guarded
        if self._take("return"):
            value = self.expression()
            self._need(";")

            def give(scope: Scope) -> None:
                raise _Return(value(scope))

            return give
        for word, signal in (("continue", _Continue), ("break", _Break)):
            if self._take(word):
                self._need(";")

                def jump(_scope: Scope, signal: type[Exception] = signal) -> None:
                    raise signal

                return jump
        change = self._assignment()
        self._need(";")
        return change

    @staticmethod
    def _repeated(first: Node | None, going: Node, advance: Node | None, body: Node) -> Node:
        def loop(scope: Scope) -> None:
            if first is not None:
                first(scope)
            while _truth(going(scope)):
                try:
                    body(scope)
                except _Continue:
                    pass
                except _Break:
                    break
                if advance is not None:
                    advance(scope)

        return loop

    def _assignment(self) -> Node:
        if self._peek() in {"var", *_TYPES} and self._peek(1) not in {".", "("}:
            self._next()
        name = self._next()
        if self._peek() in {".", "("}:
            # A call made for what it does, such as ``open.Pop()``.
            self._at -= 1
            return self._postfix(self._primary())
        if self._take("["):
            index = self.expression()
            self._need("]")
            self._need("=")
            item = self.expression()

            def put(scope: Scope) -> None:
                scope[name][index(scope)] = item(scope)

            return put
        for symbol, by in (("+", 1), ("-", -1)):
            if self._take(symbol, symbol):

                def count(scope: Scope, by: int = by) -> None:
                    scope[name] += by

                return count
        self._need("=")
        value = self.expression()

        def assign(scope: Scope) -> None:
            scope[name] = value(scope)

        return assign

    # -- expressions, loosest first --

    def expression(self) -> Node:
        if self._peek(1) == "=" and self._peek(2) == ">":
            given = self._next()
            self._need("=")
            self._need(">")
            body = self.expression()
            return lambda scope: lambda item: body({**scope, given: item})
        test = self._either()
        if not self._take("?"):
            return test
        then = self.expression()
        self._need(":")
        other = self.expression()
        return lambda scope: then(scope) if _truth(test(scope)) else other(scope)

    def _either(self) -> Node:
        left = self._both()
        while self._take("|", "|"):
            left = _joined(left, self._both(), lambda a, b: _truth(a()) or _truth(b()))
        return left

    def _both(self) -> Node:
        left = self._equal()
        while self._take("&", "&"):
            left = _joined(left, self._equal(), lambda a, b: _truth(a()) and _truth(b()))
        return left

    def _equal(self) -> Node:
        left = self._compare()
        while True:
            if self._take("=", "="):
                left = _joined(left, self._compare(), lambda a, b: a() == b())
            elif self._take("!", "="):
                left = _joined(left, self._compare(), lambda a, b: a() != b())
            else:
                return left

    def _compare(self) -> Node:
        left = self._sum()
        if self._take("as"):
            wanted = self._next()
            return lambda scope: value if _is(value := left(scope), wanted) else None
        if self._take("is"):
            kind = self._next()
            return lambda scope: _is(left(scope), kind)
        for symbol, compare in _COMPARISONS:
            if self._take(*symbol):
                return _joined(left, self._sum(), compare)
        return left

    def _sum(self) -> Node:
        left = self._product()
        while True:
            if self._take("+"):
                left = _joined(left, self._product(), lambda a, b: _added(a(), b()))
            elif self._take("-"):
                left = _joined(left, self._product(), lambda a, b: a() - b())
            else:
                return left

    def _product(self) -> Node:
        left = self._unary()
        while self._take("*"):
            left = _joined(left, self._unary(), lambda a, b: a() * b())
        return left

    def _unary(self) -> Node:
        if self._peek() == "!" and self._peek(1) != "=":
            self._next()
            operand = self._unary()
            return lambda scope: not _truth(operand(scope))
        if self._take("-"):
            operand = self._unary()
            return lambda scope: -operand(scope)
        if self._peek() == "(" and self._peek(1) in _TYPES and self._peek(2) == ")":
            kind = self._peek(1)
            self._at += 3
            operand = self._unary()
            if kind == "char":
                return lambda scope: chr(operand(scope))
            return lambda scope: _cast(operand(scope))
        if self._peek() == "(" and self._peek(1) in _JSON_TYPES and self._peek(2) == ")":
            kind = self._peek(1)
            self._at += 3
            json_operand = self._unary()
            return lambda scope: _json_cast(json_operand(scope), kind)
        return self._postfix(self._primary())

    def _arguments(self, end: str) -> list[Node]:
        values: list[Node] = []
        while not self._take(end):
            values.append(self.expression())
            self._take(",")
        return values

    def _postfix(self, value: Node) -> Node:
        while True:
            if self._take("."):
                value = _read(value, self._next())
            elif self._take("("):
                value = _called(value, self._arguments(")"))
            elif self._take("["):
                index = self.expression()
                self._need("]")
                value = _joined(value, index, lambda a, b: a()[b()])
            else:
                return value

    def _primary(self) -> Node:
        if self._take("("):
            value = self.expression()
            self._need(")")
            return value
        token = self._next()
        if token == "new":
            kind = "" if self._peek() == "[" else self._next()
            if kind in {"Stack", "HashSet"}:
                while self._peek() != "(":
                    self._next()
            if self._take("("):
                given = self._arguments(")")
                make = {
                    "Stack": _Stack,
                    "HashSet": _Names,
                    "String": lambda letters, start, size: _text(letters[start : start + size]),
                }[kind]
                return lambda scope: make(*(value(scope) for value in given))
            if kind == "char" and self._peek(1) != "]":
                self._need("[")
                room = self.expression()
                self._need("]")
                return lambda scope: [""] * room(scope)
            self._need("[")
            self._need("]")
            self._need("{")
            items = self._arguments("}")
            return lambda scope: [item(scope) for item in items]
        if token[0] in "\"'":
            text = re.sub(
                r"\\(u[0-9a-fA-F]{4}|.)",
                lambda found: (
                    chr(int(found[1][1:], 16))
                    if len(found[1]) == 5
                    else _ESCAPES.get(found[1], found[1])
                ),
                token[1:-1],
            )
            # A character outside the basic plane is written as two escapes.
            text = _text(text)
            return lambda _scope: text
        if token[0].isdigit():
            number = int(token, 0)
            return lambda _scope: number
        if token in {"true", "false", "null"}:
            constant = {"true": True, "false": False, "null": None}[token]
            return lambda _scope: constant
        return lambda scope: scope[token] if token in scope else _STATICS[token]


@lru_cache(maxsize=4096)
def _compiled(expression: str) -> Node:
    text = expression.strip()
    if not text.startswith("@"):
        return lambda _scope: expression
    for generic, plain in _GENERIC.items():
        text = text.replace(generic, plain)
    if text.startswith("@{"):
        if (error := expression_error(text)) is not None:
            raise SyntaxError(error)
        body = _Parser(text[1:]).block()

        def run(scope: Scope) -> Any:
            try:
                body(scope)
            except _Return as result:
                return result.value
            raise RuntimeError("Not every path of an expression returns a value")

        return run
    return _Parser(text[1:]).expression()


def evaluate(expression: str, context: _Named, named_values: Mapping[str, str]) -> Any:
    for name, value in named_values.items():
        expression = expression.replace("{{" + name + "}}", value)
    return _compiled(expression)({"context": context})


@dataclass
class Call:
    """One request: a validated token's claims, a key's subscription, and other headers."""

    claims: Mapping[str, Sequence[str]] | None = None
    subscription: str | None = None
    headers: Mapping[str, str | Sequence[str]] = field(default_factory=dict)
    operation: str = "chat-completions"
    # Variables the test decides itself, such as the pool model a request body names.
    given: Mapping[str, str] = field(default_factory=dict)
    body: str = "{}"
    # The gateway that serves it: the one Azure runs, or a self-hosted one's name.
    gateway: str = "managed"
    # The key itself, for a call with a subscription, and the address's own parameters.
    key: str = "key"
    query: Mapping[str, Sequence[str]] = field(default_factory=dict)


@dataclass
class Answer:
    status: int
    body: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    # The denial or attribution trace's key=value pairs.
    trace: dict[str, str] = field(default_factory=dict)
    variables: dict[str, Any] = field(default_factory=dict)
    # The attribution trace exactly as it was written.
    message: str = ""
    # The request body as the steps that ran left it.
    forwarded: str = ""
    # Every trace before a refusal, exactly as it was written.
    messages: list[str] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return self.status == 200

    @property
    def cost_center(self) -> str:
        return str(self.variables.get("mosaic-cost-center", ""))


class _Answered(Exception):
    def __init__(self, answer: Answer) -> None:
        self.answer = answer


_NAMED_VALUES = {
    "mosaic-blocked-cost-centers": "-",
    **{f"mosaic-blocked-people-{number}": "-" for number in range(1, 5)},
}


def run_policy(
    fragment: ET.Element, call: Call, *, named_values: Mapping[str, str] | None = None
) -> Answer:
    """Run a fragment for one call, up to its refusal or its attribution trace."""

    headers = _Headers(call.headers)
    if call.claims is not None:
        headers["authorization"] = ["Bearer token"]
    if call.subscription is not None:
        headers["ocp-apim-subscription-key"] = [call.key]
    variables: dict[str, Any] = {}
    request_body = _Body(call.body)
    context = _Named(
        {
            "Variables": variables,
            # Only a self-hosted gateway's traces name the call and the gateway.
            "RequestId": "call-1",
            "Elapsed": _Named({"TotalMilliseconds": 0}),
            "Deployment": _Named({"Gateway": _Named({"Id": call.gateway})}),
            "Operation": _Named({"Id": call.operation}),
            "Subscription": (
                None if call.subscription is None else _Named({"Id": call.subscription})
            ),
            "Request": _Named(
                {
                    "Headers": headers,
                    "Method": "POST",
                    "Body": request_body,
                    "Url": _Named({"Query": dict(call.query)}),
                    "OriginalUrl": _Named(
                        {"Scheme": "https", "Host": "gateway.example", "Port": 443}
                    ),
                }
            ),
        }
    )
    values = {**_NAMED_VALUES, **(named_values or {})}
    trace: dict[str, str] = {}
    messages: list[str] = []

    def text(element: ET.Element | None) -> str:
        return "" if element is None else str(evaluate(element.text or "", context, values))

    def step(element: ET.Element) -> None:
        match element.tag:
            case "set-variable":
                name = element.attrib["name"]
                variables[name] = (
                    call.given[name]
                    if name in call.given
                    else evaluate(element.attrib["value"], context, values)
                )
            case "choose":
                for option in element:
                    if option.tag == "otherwise" or (
                        evaluate(option.attrib["condition"], context, values) is True
                    ):
                        for child in option:
                            step(child)
                        break
            case "trace":
                message = text(element.find("message"))
                messages.append(message)
                trace.clear()
                for part in message.split(" "):
                    key, given, value = part.partition("=")
                    if given:
                        # The queries read the first pair with a key, so a second is lost.
                        assert key not in trace, f"{key!r} is in one trace twice: {message}"
                        trace[key] = value
                for item in element.findall("metadata"):
                    # API Management fails the whole call on an empty metadata value.
                    assert evaluate(item.attrib["value"], context, values)
                if message.startswith("mosaic-attribution"):
                    raise _Answered(
                        Answer(
                            200,
                            trace=dict(trace),
                            variables=variables,
                            message=message,
                            forwarded=request_body.text,
                        )
                    )
            case "set-body":
                request_body.text = text(element)
            case "return-response":
                status = element.find("set-status")
                assert status is not None
                raise _Answered(
                    Answer(
                        int(status.attrib["code"]),
                        text(element.find("set-body")),
                        {
                            item.attrib["name"]: text(item.find("value"))
                            for item in element.findall("set-header")
                        },
                        dict(trace),
                        variables,
                        messages=messages,
                    )
                )
            case "validate-azure-ad-token":
                if call.claims is None or "authorization" not in headers:
                    raise _Answered(Answer(401, "Token validation failed."))
                variables[element.attrib["output-token-variable-name"]] = Jwt(
                    {name: list(items) for name, items in call.claims.items()}
                )
            case "set-header" | "set-query-parameter" | "include-fragment" | "set-backend-service":
                pass
            case _:
                raise NotImplementedError(f"policy_double doesn't run <{element.tag}>")

    try:
        for child in fragment:
            step(child)
    except _Answered as answered:
        return answered.answer
    raise AssertionError("The fragment ended without a refusal or an attribution trace")
