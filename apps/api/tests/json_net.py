"""Runs policy expressions as C#, against the real JSON.NET.

``policy_double`` copies what it knows of C# and JSON.NET, so it can only show what somebody already
knew. This compiles the expressions MOSAIC wrote and runs them with the JSON.NET that PowerShell 7
ships, which is version 13. It still isn't a gateway: API Management runs its own version of both.
How it reads a body isn't documented, so this does what a Developer tier gateway showed on
24 December 2026, in run 22180776 of ``verify_bedrock_request.py``: a byte-order mark is dropped,
and as a ``JObject`` the body is its first object, whatever comes after that. ``JObject.Parse``
refuses text after the object.

Without PowerShell 7 a test that needs this is skipped, and says why. In CI it fails instead, so a
skip there can't be taken for proof.
"""

import base64
import json
import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

_UNSUITABLE = 3
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$json = [Newtonsoft.Json.Linq.JObject].Assembly
if ($PSVersionTable.PSVersion.Major -lt 7 -or $json.GetName().Version.Major -ne 13) {
    exit 3
}
$needed = @(
    'System.Runtime', 'System.Collections', 'System.Linq', 'System.Linq.Expressions',
    'System.ObjectModel', 'System.ComponentModel', 'System.ComponentModel.TypeConverter',
    'System.Text.RegularExpressions', 'System.Security.Cryptography', 'netstandard'
)
Add-Type -Path (Join-Path $PSScriptRoot 'Policy.cs') `
    -ReferencedAssemblies ($needed + $json.Location) `
    -CompilerOptions '-langversion:7.3' -IgnoreWarnings
[MosaicPolicy]::Run((Join-Path $PSScriptRoot 'calls.json'), (Join-Path $PSScriptRoot 'sent.json'))
"""
_PROGRAM = """
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

public sealed class MosaicBody {
    public string Text;
    public bool Unreadable;
    public T As<T>(bool preserveContent = false) {
        if (Unreadable && typeof(T) == typeof(string)) { throw new OutOfMemoryException(Text); }
        var text = Text;
        if (!preserveContent) { Text = null; }
        if (text != null && text.StartsWith("\\uFEFF", StringComparison.Ordinal)) {
            text = text.Substring(1);
        }
        if (typeof(T) != typeof(JObject)) { return (T)(object)text; }
        return (T)(object)JObject.Load(new JsonTextReader(new StringReader(text)));
    }
}
public interface IResponse { int StatusCode { get; } MosaicBody Body { get; } }
public sealed class MosaicResponse : IResponse {
    public int StatusCode { get; set; }
    public MosaicBody Body { get; set; }
}
public sealed class MosaicHeaders : Dictionary<string, string[]> {
    public MosaicHeaders() : base(StringComparer.OrdinalIgnoreCase) { }
    public string GetValueOrDefault(string name, string otherwise) {
        return ContainsKey(name) ? String.Join(",", this[name]) : otherwise;
    }
}
public sealed class MosaicUrl {
    public Dictionary<string, string[]> Query =
        new Dictionary<string, string[]>(StringComparer.OrdinalIgnoreCase);
}
public sealed class MosaicRequest {
    public MosaicBody Body = new MosaicBody();
    public MosaicUrl Url = new MosaicUrl();
    public MosaicHeaders Headers = new MosaicHeaders();
}
public sealed class Jwt { public IReadOnlyDictionary<string, string[]> Claims; }
public static class MosaicVariables {
    public static T GetValueOrDefault<T>(
        this Dictionary<string, object> variables, string name, T otherwise
    ) {
        return variables.ContainsKey(name) ? (T)variables[name] : otherwise;
    }
}
public sealed class MosaicContext {
    public TimeSpan Elapsed = TimeSpan.Zero;
    public MosaicRequest Request = new MosaicRequest();
    public Dictionary<string, object> Variables = new Dictionary<string, object>();
}
public static class MosaicPolicy {
    static string Read(JToken value) {
        return Encoding.UTF8.GetString(Convert.FromBase64String((string)value));
    }
    public static void Run(string from, string to) {
        var sent = new JArray();
        foreach (var call in JArray.Parse(File.ReadAllText(from))) {
            var context = new MosaicContext();
            if (call["body"].Type == JTokenType.Null) { context.Request.Body = null; }
            else {
                context.Request.Body.Text = Read(call["body"]);
                context.Request.Body.Unreadable = (bool)call["unreadable"];
            }
            foreach (var item in (JObject)call["query"]) {
                context.Request.Url.Query[item.Key] = new[] { Read(item.Value) };
            }
            foreach (var item in (JObject)call["headers"]) {
                context.Request.Headers[item.Key] = new[] { Read(item.Value) };
            }
            foreach (var item in (JObject)call["given"]) {
                context.Variables[item.Key] = Read(item.Value);
            }
            foreach (var item in (JObject)call["replies"]) {
                context.Variables[item.Key] = new MosaicResponse {
                    StatusCode = (int)item.Value["status"],
                    Body = new MosaicBody { Text = Read(item.Value["body"]) }
                };
            }
            if (call["claims"].Type != JTokenType.Null) {
                context.Variables["mosaic-validated-token"] = new Jwt {
                    Claims = ((JObject)call["claims"]).Properties().ToDictionary(
                        claim => claim.Name, claim => claim.Value.Select(Read).ToArray()
                    )
                };
            }
            var values = new JArray();
            foreach (var step in call["steps"]) {
                var given = Evaluate((int)step["expression"], context);
                context.Variables[(string)step["name"]] = given;
                var value = given is bool ? ((bool)given ? "true" : "false") : given.ToString();
                values.Add(Convert.ToBase64String(Encoding.UTF8.GetBytes(value)));
            }
            sent.Add(values);
        }
        File.WriteAllText(to, sent.ToString());
    }
    static object Evaluate(int expression, MosaicContext context) {
        switch (expression) {
%(cases)s
        }
        throw new ArgumentException();
    }
%(expressions)s
}
"""


@dataclass(frozen=True)
class Steps:
    """A request body, and the expressions to run on it, each kept in the variable it names.

    ``body`` is None for a call that has none.

    ``claims`` are the validated token's, for a call that brought one, and ``given`` is what other
    variables already hold. ``replies`` are the status and body of what ``send-request`` got back,
    by variable. As on a gateway, a body read without keeping it can't be read again. An
    ``unreadable`` body can be read as JSON but not as text, and the error quotes it. The request's
    own ``headers`` and ``query`` are empty unless a call gives them.
    """

    body: str | None
    expressions: Sequence[tuple[str, str]]
    claims: Mapping[str, Sequence[str]] | None = None
    given: Mapping[str, str] = field(default_factory=dict)
    replies: Mapping[str, tuple[int, str]] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    unreadable: bool = False
    query: Mapping[str, str] = field(default_factory=dict)


def _method(index: int, expression: str) -> str:
    code = expression.strip().removeprefix("@")
    block = code if code.startswith("{") else f"{{ return {code}; }}"
    return f"    static object E{index}(MosaicContext context) {block}"


def _encoded(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def _unavailable(reason: str) -> None:
    if os.environ.get("CI"):
        pytest.fail(reason)
    pytest.skip(reason)


def run_expressions(folder: Path, calls: Sequence[Steps]) -> list[list[str]]:
    """What each expression of each call gave, in order. An exception it doesn't catch fails."""

    pwsh = shutil.which("pwsh")
    if pwsh is None:
        _unavailable("PowerShell 7 isn't installed, so the expressions can't be run as C#.")
        raise AssertionError
    texts = list(dict.fromkeys(text for call in calls for _, text in call.expressions))
    program = _PROGRAM % {
        "cases": "\n".join(
            f"            case {index}: return E{index}(context);" for index in range(len(texts))
        ),
        "expressions": "\n".join(_method(index, text) for index, text in enumerate(texts)),
    }
    (folder / "Policy.cs").write_text(program, encoding="utf-8")
    (folder / "run.ps1").write_text(_SCRIPT, encoding="utf-8")
    # In base64, so nothing on the way can read a body as JSON or as a date.
    (folder / "calls.json").write_text(
        json.dumps(
            [
                {
                    "body": None if call.body is None else _encoded(call.body),
                    "unreadable": call.unreadable,
                    "query": {name: _encoded(value) for name, value in call.query.items()},
                    "headers": {name: _encoded(value) for name, value in call.headers.items()},
                    "given": {name: _encoded(value) for name, value in call.given.items()},
                    "replies": {
                        name: {"status": status, "body": _encoded(text)}
                        for name, (status, text) in call.replies.items()
                    },
                    "claims": None if call.claims is None else {
                        name: [_encoded(value) for value in values]
                        for name, values in call.claims.items()
                    },
                    "steps": [
                        {"name": name, "expression": texts.index(text)}
                        for name, text in call.expressions
                    ],
                }
                for call in calls
            ]
        ),
        encoding="utf-8",
    )
    done = subprocess.run(
        [pwsh, "-NoProfile", "-NonInteractive", "-File", str(folder / "run.ps1")],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if done.returncode == _UNSUITABLE:
        _unavailable("This PowerShell isn't version 7 with JSON.NET 13.")
    assert done.returncode == 0, done.stdout + done.stderr
    return [
        [base64.b64decode(value).decode() for value in values]
        for values in json.loads((folder / "sent.json").read_text(encoding="utf-8"))
    ]
