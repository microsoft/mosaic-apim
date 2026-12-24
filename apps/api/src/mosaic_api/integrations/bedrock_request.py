"""What a standalone Bedrock Messages request may hold, and whether it could use the prompt cache.

A cache write costs more than ordinary input and a cache read costs less, and nothing API
Management logs says how many of a call's tokens were either (ADR 0019). But caching is opt-in:
Anthropic documents that a call has to send ``cache_control``, and AWS that Claude Sonnet 5 has no
implicit caching. So a call without that field used no cache, and the gateway can see that in the
request, streamed or not, without reading the answer.

The gateway already reads the request to refuse what the reviewed contract doesn't allow.
:func:`_rules` is the one list of what it refuses. It's written in two forms:

- :func:`checked_request`, for a gateway in Azure Commercial, also says whether the call may cache.
- :func:`request_refused`, for one in Azure Government, only refuses. That gateway can't count
  Claude's tokens, so nothing would use the answer, and there's no Government gateway to prove a
  changed policy on.
"""

from mosaic_api.integrations.bedrock_govcloud import StandaloneContract
from mosaic_api.integrations.policy_text import _expression, _literal

# What the check found. Only these three words are ever kept, so nothing a caller wrote is.
REQUEST_VARIABLE = "mosaic-bedrock-request"
REQUEST_REFUSED = "refuse"
NEVER_CACHES, MAY_CACHE = "0", "1"

_CACHE_FIELD = "cache_control"
# A JSON escape for a letter or an underscore, the only ones that could spell part of that name.
# Escapes for anything else are common in ordinary messages: .NET writes a backtick as \u0060.
_ESCAPED_LETTER = r"\\u00(?:[46][1-9A-Fa-f]|[57][0-9Aa]|5[Ff])"


def _rules(contract: StandaloneContract, read_body: list[str], refuse: str) -> list[str]:
    """Lines that run ``refuse`` for a request outside the contract, and go on past any other.

    ``read_body`` declares ``body``, the request as a ``JObject``. The lines leave a ``try`` open,
    so that a body that can't be read is refused by the ``catch`` the caller adds.
    """

    # The model's documented provider bound is not a MOSAIC generation default.
    maximum, thinking = contract.max_output_tokens, contract.thinking
    return [
        # Another version or a beta could change what the request and the answer mean.
        'var version = context.Request.Headers.GetValueOrDefault("anthropic-version", "");',
        f'if (version != "" && version != "2023-06-01") {{ {refuse} }}',
        f'if (context.Request.Headers.ContainsKey("anthropic-beta")) {{ {refuse} }}',
        "try {",
        *read_body,
        'if (body["anthropic_beta"] != null || body["anthropic_version"] != null) '
        f"{{ {refuse} }}",
        'var maximum = body["max_tokens"];',
        "if (maximum == null || maximum.Type != JTokenType.Integer ||",
        f"    (decimal)maximum <= 0 || (decimal)maximum > {maximum}) {{ {refuse} }}",
        'var stream = body["stream"];',
        f"if (stream != null && stream.Type != JTokenType.Boolean) {{ {refuse} }}",
        'var thinking = body["thinking"];',
        "if (thinking != null && (!(thinking is JObject) || "
        f'((string)thinking["type"] != "{thinking[0]}" && '
        f'(string)thinking["type"] != "{thinking[1]}") || '
        f'thinking["budget_tokens"] != null)) {{ {refuse} }}',
        # A tier has its own price.
        'var tier = body["service_tier"];',
        f"if (tier != null) {{ {refuse} }}",
        'var messages = body["messages"] as JArray;',
        f"if (messages == null || messages.Count == 0) {{ {refuse} }}",
        # Only tools the caller's application runs. The provider's own would call other services.
        'var tools = body["tools"] as JArray;',
        f'if (body["tools"] != null && tools == null) {{ {refuse} }}',
        "if (tools != null) { foreach (var tool in tools) {",
        f"if (!(tool is JObject)) {{ {refuse} }}",
        'var type = (string)tool["type"];',
        'if (type == null || type == "custom") {',
        f'if (!(tool["input_schema"] is JObject)) {{ {refuse} }}',
        '} else if (type != "computer_toolset_20260801" && '
        'type != "browser_toolset_20260801" && type != "bash_20250124" && '
        f'type != "text_editor_20250728" && type != "memory_20250818") {{ {refuse} }}',
        "} }",
    ]


def request_refused(contract: StandaloneContract) -> str:
    """A condition that is true for a request outside the contract."""

    read_body = ["var body = context.Request.Body.As<JObject>(preserveContent: true);"]
    return _expression([
        *_rules(contract, read_body, "return true;"),
        "return false;",
        "} catch { return true; }",
    ])


def checked_request(contract: StandaloneContract) -> str:
    """One word for :data:`REQUEST_VARIABLE`: the request is refused, never caches, or may cache.

    The caller's text is read once and parsed from there, because a body can be 10 MB. It's the
    text that is searched, not the JSON: of two fields with one name JSON.NET keeps the last, and
    AWS may not. The field counts wherever it's written, even in a message that only mentions it,
    and so does an escape that could spell part of its name. If the search itself fails, the call
    may cache. So a doubt can leave a call without a price, but can't give it a wrong one.
    """

    refuse = f"return {_literal(REQUEST_REFUSED)};"
    read_body = [
        "var text = context.Request.Body.As<string>(preserveContent: true);",
        "var body = JObject.Parse(text);",
    ]
    return _expression([
        *_rules(contract, read_body, refuse),
        "try {",
        f"return text.IndexOf({_literal(_CACHE_FIELD)}, StringComparison.OrdinalIgnoreCase) < 0",
        "    && !System.Text.RegularExpressions.Regex.IsMatch("
        f"text, {_literal(_ESCAPED_LETTER)})",
        f"    ? {_literal(NEVER_CACHES)} : {_literal(MAY_CACHE)};",
        f"}} catch {{ return {_literal(MAY_CACHE)}; }}",
        f"}} catch {{ {refuse} }}",
    ])


def is_request_refused() -> str:
    """A condition that is true when :func:`checked_request` refused the request."""

    return f"@({_FOUND} == {_literal(REQUEST_REFUSED)})"


_FOUND = f"(string)context.Variables[{_literal(REQUEST_VARIABLE)}]"
# The attribution trace's key, its value, and the Application Insights property that repeats it.
CACHE_KEY = ("p", _FOUND, "mosaic-prompt-cache")
