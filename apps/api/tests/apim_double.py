"""An in-process stand-in for the Azure Resource Manager APIM surface.

Tests drive the real ``ArmClient``/``ApimClient``/``InventoryCollector`` against this transport so
paging, error mapping, policy parsing, and AI detection are all covered by the same fixture.
"""

import hashlib
import json
import re
import time
from typing import Any
from xml.etree import ElementTree as ET
from xml.parsers import expat

import httpx
from azure.core.credentials import AccessToken

SUBSCRIPTION_ID = "00000000-0000-0000-0000-000000000000"
RESOURCE_GROUP = "rg-contoso-dev"
SERVICE_NAME = "apim-contoso-dev"
APIM_PRINCIPAL_ID = "11111111-1111-1111-1111-111111111111"
# A documentation address (RFC 5737), so no test ever names a real gateway's egress.
APIM_PUBLIC_IP = "203.0.113.10"
RESOURCE_ID = (
    f"/subscriptions/{SUBSCRIPTION_ID}"
    f"/resourceGroups/{RESOURCE_GROUP}"
    f"/providers/Microsoft.ApiManagement/service/{SERVICE_NAME}"
)

READER_PERMISSIONS = [
    {
        "actions": [
            "Microsoft.ApiManagement/service/*/read",
            "Microsoft.ApiManagement/service/read",
        ],
        "notActions": ["Microsoft.ApiManagement/service/users/keys/read"],
    }
]
CONTRIBUTOR_PERMISSIONS = [
    {"actions": ["Microsoft.ApiManagement/service/*"], "notActions": []}
]

CHAT_API_POLICY = """
<policies>
  <inbound>
    <base />
    <authentication-managed-identity resource="https://cognitiveservices.azure.com" />
    <llm-token-limit counter-key="@(context.Subscription.Id)" tokens-per-minute="10000"
                     estimate-prompt-tokens="true" />
    <set-header name="Authorization" exists-action="override">
      <value>Bearer sk-live-not-a-real-key</value>
    </set-header>
    <set-backend-service
      base-url="https://contoso-fn.azurewebsites.net/api?code=FunctionKeySecret" />
    <acme-custom-guard mode="strict" />
  </inbound>
</policies>
"""

GLOBAL_POLICY = """
<policies>
  <inbound>
    <base />
    <rate-limit calls="600" renewal-period="60" />
  </inbound>
</policies>
"""

MOSAIC_FRAGMENT = """
<fragment>
  <llm-token-limit counter-key="@(context.Subscription.Id)" tokens-per-minute="2000" />
</fragment>
"""

STABLE_API_VERSION = "2024-05-01"
MCP_API_VERSION = "2025-09-01-preview"
OPERATION_PREFIX = "/mosaic-test-operations/"

# Resources the fake serves without anything having written them, so a reference to one resolves.
STATIC_RESOURCES: frozenset[str] = frozenset(
    {
        "apis/chat-api",
        "apis/echo-api",
        "apis/orders-mcp",
        "apis/weather-mcp",
        "backends/foundry-pool",
        "products/gold",
        "policyFragments/mosaic-rate-standard",
    }
)
_BACKEND_REFERENCE = re.compile(r"<set-backend-service\b[^>]*?\bbackend-id=([\"'])(.*?)\1")
_FRAGMENT_REFERENCE = re.compile(r"<include-fragment\b[^>]*?\bfragment-id=([\"'])(.*?)\1")
_NAMED_VALUE_REFERENCE = re.compile(r"\{\{([^{}]+)\}\}")

# API Management parses a multi-statement policy expression, @{ ... }, with Razor. Razor refuses a
# control-flow statement whose body isn't a braced block, and API Management refuses the policy.
_SINGLE_STATEMENT = (
    'Expected a "{{" but found a "{found}". Block statements must be enclosed in "{{" and "}}". '
    "You cannot use single-statement control-flow statements in CSHTML pages. For example, the "
    "following is not allowed:\r\n\r\n@if(isLoggedIn)\r\n    <p>Hello, @user</p>\r\n\r\n"
    'Instead, wrap the contents of the block in "{{}}":\r\n\r\n@if(isLoggedIn) {{\r\n'
    "    <p>Hello, @user</p>\r\n}}"
)
_INVALID_FRAGMENT_EXPRESSION = "The policy fragment contains invalid policy expression."
# Microsoft's set-header page: these can't be appended, overridden or deleted.
_KEPT_HEADERS = frozenset({"connection", "content-length", "keep-alive", "transfer-encoding"})
# Statements whose parenthesized condition, when present, must be followed by a braced body.
_CONDITIONED_STATEMENTS = frozenset({"if", "for", "foreach", "while", "switch", "lock"})
_BRACKETS = {"(": ")", "[": "]", "{": "}"}
# Verbatim strings (@"..." with "" for a quote), then regular strings and characters, whose escapes
# are a backslash and the character after it. Interpolated strings are read as plain ones.
_CSHARP_LITERAL = re.compile(
    r'(?:\$@|@\$?)"(?:[^"]|"")*"|\$?"(?:[^"\\\r\n]|\\.)*"|\'(?:[^\'\\\r\n]|\\.)+\''
)
_CSHARP_LITERAL_START = re.compile(r"(?:\$@|@\$?|\$)?[\"']")
# Identifiers, keywords and numbers. A verbatim identifier such as @if keeps its @, so it is never
# mistaken for the keyword.
_CSHARP_WORD = re.compile(r"@?[A-Za-z_][A-Za-z0-9_]*|[0-9][A-Za-z0-9_.]*")


class _Refused(Exception):
    """Why Razor refuses an expression."""


def _csharp_tokens(code: str) -> list[str]:
    """C# tokens, with literals read whole and whitespace and comments dropped, as Razor reads them.

    A string or character literal is a single token, so a keyword, bracket or brace inside one is
    never read as code.
    """

    tokens: list[str] = []
    index = 0
    while index < len(code):
        if code[index].isspace():
            index += 1
        elif code.startswith("//", index):
            end = code.find("\n", index)
            index = len(code) if end < 0 else end + 1
        elif code.startswith("/*", index):
            end = code.find("*/", index + 2)
            if end < 0:
                raise _Refused(
                    "End of file was reached before the end of the block comment. All comments "
                    'started with "/*" sequence must be terminated with a matching "*/" sequence.'
                )
            index = end + 2
        elif literal := _CSHARP_LITERAL.match(code, index):
            tokens.append(literal.group())
            index = literal.end()
        elif _CSHARP_LITERAL_START.match(code, index):
            raise _Refused(
                'Unterminated string literal. Strings that start with a quotation mark (") must '
                "be terminated before the end of the line."
            )
        elif word := _CSHARP_WORD.match(code, index):
            tokens.append(word.group())
            index = word.end()
        else:
            tokens.append(code[index])
            index += 1
    return tokens


class _RazorCodeBlock:
    """Just enough of Razor's C# code parser to find a control-flow body that isn't a block.

    Like Razor, it reads statements only at the start of a statement: a lambda or initializer inside
    a statement, or inside a condition, is balanced and skipped rather than parsed.
    """

    def __init__(self, tokens: list[str]) -> None:
        self._tokens = tokens
        self._index = 0

    def _peek(self) -> str:
        return self._tokens[self._index] if self._index < len(self._tokens) else ""

    def _accept(self, token: str) -> bool:
        if self._peek() != token:
            return False
        self._index += 1
        return True

    def block(self) -> None:
        if not self._accept("{"):
            raise _Refused(_SINGLE_STATEMENT.format(found=self._peek()))
        while self._peek() not in {"}", ""}:
            self._statement()
        if not self._accept("}"):
            raise _Refused('The code block is missing a closing "}" character.')

    def _statement(self) -> None:
        token = self._peek()
        if token == "{":
            self.block()
        elif token in _CONDITIONED_STATEMENTS or (token == "using" and self._next_is("(")):
            self._conditioned()
            while token == "if" and self._accept("else"):
                if self._peek() != "if":
                    self.block()
                    break
                self._conditioned()
        elif self._accept("do"):
            self.block()
            if self._accept("while"):
                self._condition()
                self._accept(";")
        elif self._accept("try"):
            self.block()
            # An exception filter, catch (...) when (...), is refused as System.Web.Razor refuses
            # it. Newer Razor reads one, but which parser API Management runs isn't documented.
            while self._peek() == "catch":
                self._conditioned()
            if self._accept("finally"):
                self.block()
        elif token in {"case", "default"}:
            # A switch label is read to its colon, so the statement after it is read as one.
            while self._peek() not in {":", "}", ""}:
                self._index += 1
            self._accept(":")
        else:
            while self._peek() not in {";", "}", ""}:
                if self._peek() in _BRACKETS:
                    self._balance()
                else:
                    self._index += 1
            self._accept(";")

    def _conditioned(self) -> None:
        """A keyword and its condition, then the braced body Razor requires after the condition.

        Razor leaves a keyword without a condition, such as a general ``catch``, to the C# compiler,
        so whatever follows it is read as the next statement.
        """

        self._index += 1
        if self._peek() == "(":
            self._balance()
            self.block()

    def _next_is(self, token: str) -> bool:
        return self._index + 1 < len(self._tokens) and self._tokens[self._index + 1] == token

    def _condition(self) -> None:
        if self._peek() == "(":
            self._balance()

    def _balance(self) -> None:
        left = self._peek()
        right = _BRACKETS[left]
        depth = 0
        while self._index < len(self._tokens):
            token = self._tokens[self._index]
            self._index += 1
            depth += (token == left) - (token == right)
            if depth == 0:
                return
        raise _Refused(f'An opening "{left}" is missing the corresponding closing "{right}".')


def expression_error(expression: str) -> str | None:
    """Why API Management refuses a multi-statement ``@{ ... }`` expression, or None.

    Razor requires the body of ``if (...)``, ``else``, ``for (...)``, ``foreach (...)``,
    ``while (...)``, ``do``, ``switch (...)``, ``lock (...)``, ``using (...)``, ``try``,
    ``catch (...)`` and ``finally`` to be a braced block: ``if (x) return y;`` is refused and
    ``if (x) { return y; }`` is not. Only Razor's parse is modelled, not the C# compiler that runs
    after it.
    """

    code = expression.strip()
    if not code.startswith("@{"):
        return None
    try:
        _RazorCodeBlock(_csharp_tokens(code[1:])).block()
    except _Refused as refused:
        return str(refused)
    return None


def policy_expression_error(xml: str) -> tuple[str, int, int, str] | None:
    """The first multi-statement expression in a policy that API Management refuses, if any.

    Returns the element holding it, the line and column where that element's name starts, and
    Razor's reason. A document that isn't well-formed XML is not examined.
    """

    found: list[tuple[str, int, int, str]] = []
    open_elements: list[tuple[str, int, int, list[str]]] = []
    parser = expat.ParserCreate()

    def start(name: str, attributes: dict[str, str]) -> None:
        line, column = parser.CurrentLineNumber, parser.CurrentColumnNumber + 2
        open_elements.append((name, line, column, []))
        found.extend((name, line, column, value) for value in attributes.values())

    def text(data: str) -> None:
        if open_elements:
            open_elements[-1][3].append(data)

    def end(_name: str) -> None:
        name, line, column, parts = open_elements.pop()
        found.append((name, line, column, "".join(parts)))

    parser.StartElementHandler = start
    parser.CharacterDataHandler = text
    parser.EndElementHandler = end
    try:
        parser.Parse(xml, True)
    except expat.ExpatError:
        return None
    for name, line, column, value in sorted(found, key=lambda item: item[1:3]):
        reason = expression_error(value)
        if reason is not None:
            return name, line, column, reason
    return None


def backend_section_error(xml: str) -> tuple[str, int, int, str] | None:
    """API Management's refusal of a backend section with more than one policy, if there is one.

    A gateway gave this on 23 December 2026, for four policies beside each other. It accepted the
    same four inside one ``retry``. A document that isn't well-formed XML is not examined.
    """

    path: list[str] = []
    section, held = (0, 0), 0
    parser = expat.ParserCreate()

    def start(name: str, _attributes: dict[str, str]) -> None:
        nonlocal section, held
        path.append(name)
        if path == ["policies", "backend"]:
            section = (parser.CurrentLineNumber, parser.CurrentColumnNumber + 2)
        elif len(path) == 3 and path[:2] == ["policies", "backend"]:
            held += 1

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _name: path.pop()
    try:
        parser.Parse(xml, True)
    except expat.ExpatError:
        return None
    if held < 2:
        return None
    return "backend", *section, "backend section allows only one policy to be specified."


def removed_header_error(xml: str) -> tuple[str, int, int, str] | None:
    """API Management's refusal of a ``set-header`` that changes a header it keeps, if any.

    A gateway gave this on 24 December 2026, for a fragment that deleted ``Host``. Microsoft doesn't
    document that one. It does document four that can't be appended, overridden or deleted, and the
    wording for those is this double's. A document that isn't well-formed XML is not examined.
    """

    found: list[tuple[str, int, int, str]] = []
    parser = expat.ParserCreate()

    def start(name: str, attributes: dict[str, str]) -> None:
        header, action = attributes.get("name", "").casefold(), attributes.get("exists-action")
        if name == "set-header" and (
            header in _KEPT_HEADERS or (header == "host" and action == "delete")
        ):
            reason = "Header can't be removed." if action == "delete" else "Header can't be set."
            at = (parser.CurrentLineNumber, parser.CurrentColumnNumber + 2)
            found.append((name, *at, reason))

    parser.StartElementHandler = start
    try:
        parser.Parse(xml, True)
    except expat.ExpatError:
        return None
    return found[0] if found else None


def _element_error(element: str, line: int, column: int, reason: str) -> dict[str, Any]:
    """The error API Management gives for one element of a policy."""

    where = f"Error in element '{element}' on line {line}, column {column}"
    return {
        "code": "ValidationError",
        "message": "One or more fields contain incorrect values:",
        "details": [
            {
                "code": "ValidationError",
                "target": element,
                "message": f"{where}: {reason}",
            }
        ],
    }


class FakeCredential:
    def __init__(self) -> None:
        self.token_requests = 0

    async def get_token(self, *scopes: str, **kwargs: Any) -> AccessToken:
        self.token_requests += 1
        return AccessToken("fake-token", int(time.time()) + 3600)

    async def close(self) -> None:
        return None


def _is_api(suffix: str) -> bool:
    parts = suffix.split("/")
    return len(parts) == 2 and parts[0] == "apis"


class FakeApim:
    """A small but realistic API Management instance."""

    def __init__(
        self,
        *,
        permissions: list[dict[str, Any]] | None = None,
        service_status: int = 200,
        permissions_status: int = 200,
        supports_mcp: bool = True,
        sku_name: str | None = "Developer",
        rejects_dot_paths: bool = True,
    ) -> None:
        self.permissions = READER_PERMISSIONS if permissions is None else permissions
        self.service_status = service_status
        self.permissions_status = permissions_status
        # The gateway's own policy, for all APIs. None is a service that never saved one.
        self.service_policy: str | None = GLOBAL_POLICY
        # API Management services created since about October 2026 refuse an API path that starts
        # with "." (such as ".well-known/..."), as ARM validation. Older services still take one.
        self.rejects_dot_paths = rejects_dot_paths
        # None omits the SKU entirely, as if ARM described the service without one.
        self.sku_name = sku_name
        # Mirrors a service that has not been upgraded to the preview management contract. Such a
        # service rejects the version outright rather than returning an empty list.
        self.supports_mcp = supports_mcp
        self.requests: list[str] = []
        self.http_calls: list[dict[str, Any]] = []
        self.failures: dict[str, int] = {}
        self.persistent_failures: dict[str, int] = {}
        # Writes are recorded in order so tests can assert dependency ordering and rollback
        # direction, and stored so a later read observes what a write created.
        self.writes: list[tuple[str, str]] = []
        self.written: dict[str, dict[str, Any]] = {}
        self.write_failures: dict[str, int] = {}
        self.write_failures_after: dict[str, tuple[int, int]] = {}
        # Policy text API Management refuses, by resource, wherever a write contains it.
        self.refused_text: dict[str, str] = {}
        # The error object a refused write's body carries, as Azure says why it refused it.
        self.write_errors: dict[str, dict[str, Any]] = {}
        # A resource removed just before another is written, as if someone else had deleted it.
        self.removals: dict[str, str] = {}
        self.delete_failures: dict[str, int] = {}
        self.async_writes: set[str] = set()
        self.operation_polls: dict[str, int] = {}
        self.operation_result: dict[str, str] = {}
        self.operation_errors: dict[str, dict[str, Any]] = {}
        # A policy fragment write is answered with a Location header and validated afterwards, as
        # API Management does. Each poll body is kept here under the asyncId its URL carries.
        self.location_operations: dict[str, dict[str, Any]] = {}
        self._async_ids = 0
        # Every write that named a resource that did not exist yet, as (written, named). API
        # Management fails a fragment that routes to a missing backend; other references are only
        # recorded, so a test can assert an apply created everything after what it names.
        self.dangling_references: list[tuple[str, str]] = []
        # ARM reports a system-assigned principal at the top level, but a user-assigned one only
        # under userAssignedIdentities. Tests override this to cover both shapes.
        self.identity: dict[str, Any] | None = {
            "type": "SystemAssigned",
            "principalId": APIM_PRINCIPAL_ID,
        }
        # No virtual network, as the live dev gateway has none. Tests override these to cover
        # private and firewalled model endpoints.
        self.virtual_network_type: str | None = "None"
        self.public_ip_addresses: list[str] = [APIM_PUBLIC_IP]
        # Set when a NAT gateway carries the service's outbound calls instead.
        self.outbound_public_ip_addresses: list[str] = []
        self.additional_locations: list[dict[str, Any]] = []
        self.tags: dict[str, str] | None = None
        # What API Management reports after it last read a Key Vault-backed named value's secret,
        # by named value. Anything but Success means its identity couldn't read the secret.
        self.named_value_status: dict[str, str] = {}
        # Every call that would have returned a named value's secret. MOSAIC must never make one.
        self.list_value_calls: list[str] = []
        # Resources a test adds to the estate a sync reads, beside the fixed ones. Each API is its
        # definition, its operations, and its policy, or None when it has no policy.
        self.extra_backends: list[dict[str, Any]] = []
        self.extra_apis: list[tuple[dict[str, Any], list[dict[str, Any]], str | None]] = []
        self.create_outcomes: dict[str, int] = {}

    def seed_self_hosted(self, name: str, *, resource_id: str = RESOURCE_ID) -> None:
        self.seed(f"gateways/{name}", {"id": f"{resource_id}/gateways/{name}", "properties": {}})

    def delete_self_hosted(self, name: str) -> None:
        """Delete a gateway resource, as somebody does in the Azure portal.

        Its links to APIs are its children, so this takes them too. The APIs stay. No live service
        has shown that to this project yet.
        """

        for suffix in [key for key in self.written if f"{key}/".startswith(f"gateways/{name}/")]:
            del self.written[suffix]

    def fail_once(self, path_suffix: str, status_code: int) -> None:
        self.failures[path_suffix] = status_code

    def fail_always(self, path_suffix: str, status_code: int) -> None:
        self.persistent_failures[path_suffix] = status_code

    def fail_write(
        self, path_suffix: str, status_code: int = 500, *, error: dict[str, Any] | None = None
    ) -> None:
        """Refuse every write of a resource, with ``error`` as the error object Azure returns."""

        self.write_failures[path_suffix] = status_code
        if error is not None:
            self.write_errors[path_suffix] = error

    def refuse_policy_containing(self, path_suffix: str, text: str) -> None:
        """Refuse a policy for what it says, and accept any other, as API Management does.

        ``fail_write`` refuses every write of a resource, so it would also refuse the policy that
        was there before.
        """

        self.refused_text[path_suffix] = text

    def fail_write_after(
        self, path_suffix: str, successful_writes: int, status_code: int = 500
    ) -> None:
        self.write_failures_after[path_suffix] = (successful_writes, status_code)

    def remove_before_write(self, path_suffix: str, removed: str) -> None:
        """Delete ``removed`` when ``path_suffix`` is next written, as if someone else just had.

        An operator deleting a backend while an apply runs is how an update of the fragment that
        routes to it comes to name a backend that does not exist.
        """

        self.removals[path_suffix] = removed

    def fail_delete(self, path_suffix: str, status_code: int = 500) -> None:
        """Let a resource be created but refuse to remove it, so rollback itself has to fail."""

        self.delete_failures[path_suffix] = status_code

    def make_async(
        self,
        path_suffix: str,
        *,
        polls: int = 1,
        result: str = "Succeeded",
        error: dict[str, Any] | None = None,
    ) -> None:
        """Make one write return 202 and settle only after ``polls`` in-progress responses.

        ``error`` is the ``error`` object the settled operation reports, as Azure says why an
        operation failed. Policy fragments ignore this: they always answer through a Location
        poll, and fail it only when their routing names a missing backend or a policy expression
        is one API Management refuses.
        """

        self.async_writes.add(path_suffix)
        self.operation_polls[path_suffix] = polls
        self.operation_result[path_suffix] = result
        if error is not None:
            self.operation_errors[path_suffix] = error

    def seed(self, path_suffix: str, payload: dict[str, Any] | None = None) -> None:
        """Pretend a resource already exists, so a plan reports update rather than create."""

        self.written[path_suffix] = payload or {"properties": {}}

    def write_paths(self, method: str | None = None) -> list[str]:
        return [suffix for verb, suffix in self.writes if method is None or verb == method]

    def gateway_follows(self, gateway: str, api: str) -> bool:
        """Whether the running self-hosted gateway has the API, going by what a live one did.

        It dropped an API that was detached and then deleted. When the next change to any of its
        attachments put that same API back, it called the change out of date and ignored it.
        """

        link = f"gateways/{gateway}/apis/{api}"
        has = ignores_next = False
        last: tuple[str, str] | None = None
        attached: set[str] = set()
        for verb, suffix in self.writes:
            if (verb, suffix) == ("DELETE", f"apis/{api}"):
                ignores_next = last == ("DELETE", link)
            if not suffix.startswith(f"gateways/{gateway}/apis/"):
                continue
            if verb == "PUT" and suffix in attached:
                continue
            (attached.add if verb == "PUT" else attached.discard)(suffix)
            if suffix == link:
                has = verb == "PUT" and not ignores_next
            ignores_next = False
            last = (verb, suffix)
        return has

    def _maybe_fail(self, suffix: str) -> httpx.Response | None:
        status_code = self.persistent_failures.get(suffix) or self.failures.pop(suffix, None)
        if status_code is None:
            return None
        headers = {"Retry-After": "0"} if status_code == 429 else {}
        return httpx.Response(
            status_code,
            json={"error": {"message": f"injected {status_code}"}},
            headers=headers,
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.requests.append(path)
        if path.startswith(OPERATION_PREFIX):
            return self._operation(path)
        if not path.startswith(RESOURCE_ID):
            return httpx.Response(404, json={"error": {"message": "unknown resource"}})
        suffix = path[len(RESOURCE_ID) :].strip("/")
        body: Any = None
        if request.content:
            try:
                body = json.loads(request.content)
            except ValueError:
                body = request.content.decode(errors="replace")
        self.http_calls.append(
            {
                "method": request.method,
                "path": suffix,
                "api_version": request.url.params.get("api-version"),
                "body": body,
            }
        )
        if request.method in {"PUT", "DELETE"}:
            return self._write(request, suffix)
        if suffix.endswith("/listValue"):
            self.list_value_calls.append(suffix)
            return httpx.Response(403, json={"error": {"message": "listValue is not for MOSAIC"}})
        async_id = request.url.params.get("azure-asyncId")
        if async_id is not None:
            return self._location_poll(async_id)
        injected = self._maybe_fail(suffix)
        if injected is not None:
            return injected
        api_version = request.url.params.get("api-version")
        if api_version == MCP_API_VERSION and not self.supports_mcp:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "code": "InvalidApiVersionParameter",
                        "message": (
                            f"The api-version '{MCP_API_VERSION}' is invalid. "
                            "The supported versions are '2024-05-01'."
                        ),
                    }
                },
            )
        gateway_apis = self._gateway_apis(suffix)
        if gateway_apis is not None:
            return gateway_apis
        if suffix in self.written:
            stored = self._written_resource(suffix)
            if request.url.params.get("format") == "rawxml":
                stored = self._reindented(stored)
            return httpx.Response(200, json=stored, headers={"ETag": self._etag(suffix)})
        product_apis = self._written_product_apis(suffix)
        if product_apis is not None:
            return product_apis
        operations = self._written_operations(suffix)
        if operations is not None:
            return operations
        page = request.url.params.get("page")
        return self._route(suffix, page, request.url.params.get("$filter"))

    @staticmethod
    def _reindented(resource: dict[str, Any]) -> dict[str, Any]:
        """A policy as Azure returns it: the same content, but never the text that was sent.

        Comments are kept, so an edit that only adds one still shows.
        """

        properties = resource.get("properties")
        value = properties.get("value") if isinstance(properties, dict) else None
        if not isinstance(value, str):
            return resource
        try:
            root = ET.fromstring(
                value, parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
            )
        except ET.ParseError:
            return resource
        ET.indent(root, "\t")
        text = ET.tostring(root, encoding="unicode").replace("\n", "\r\n")
        return {**resource, "properties": {**properties, "value": text}}

    def returned_policy(self, suffix: str) -> str:
        """The text a read of a written policy returns, which isn't the text that was written."""

        value = self._reindented(self._written_resource(suffix))["properties"]["value"]
        assert isinstance(value, str)
        return value

    def _gateway_apis(self, suffix: str) -> httpx.Response | None:
        """The APIs a self-hosted gateway serves. Azure lists them, but won't return just one."""

        parts = suffix.split("/")
        if parts[0] != "gateways" or parts[2:3] != ["apis"]:
            return None
        if len(parts) > 3:
            return httpx.Response(
                405,
                json={"Message": "The requested resource does not support http method 'GET'."},
            )
        if f"gateways/{parts[1]}" not in self.written:
            return httpx.Response(404, json={"error": {"message": "Gateway not found."}})
        prefix = f"{suffix}/"
        return self._collection(
            [self._written_resource(key) for key in self.written if key.startswith(prefix)]
        )

    def _written_operations(self, suffix: str) -> httpx.Response | None:
        """Serve the operations writes created on a written API, as a later listing would."""

        if not suffix.startswith("apis/") or not suffix.endswith("/operations"):
            return None
        api = suffix[: -len("/operations")]
        if api not in self.written:
            return None
        prefix = f"{suffix}/"
        return self._collection(
            [
                self._written_resource(key)
                for key in sorted(self.written)
                if key.startswith(prefix) and "/" not in key[len(prefix) :]
            ]
        )

    def _written_product_apis(self, suffix: str) -> httpx.Response | None:
        """Serve the product/API links a write created, so a re-plan sees its own effects."""

        if not suffix.startswith("products/") or not suffix.endswith("/apis"):
            return None
        product = suffix[: -len("/apis")]
        if product not in self.written:
            return None
        prefix = f"{suffix}/"
        return self._collection(
            [
                {"name": key[len(prefix) :], "properties": {}}
                for key in sorted(self.written)
                if key.startswith(prefix)
            ]
        )

    def _etag(self, suffix: str) -> str:
        """Another one whenever the content is, however it got there."""

        content = json.dumps(self.written[suffix], sort_keys=True).encode()
        return f'"{hashlib.sha256(content).hexdigest()[:16]}"'

    def _written_resource(self, suffix: str) -> dict[str, Any]:
        stored = self.written[suffix]
        properties = stored.get("properties")
        if isinstance(properties, dict) and isinstance(properties.get("mcpProperties"), dict):
            # Azure accepts an MCP server's transport without ever reporting it back.
            reported = {**properties["mcpProperties"]}
            reported.pop("transportType", None)
            stored = {**stored, "properties": {**properties, "mcpProperties": reported}}
        return {"name": suffix.rsplit("/", 1)[-1], **stored}

    def _write(self, request: httpx.Request, suffix: str) -> httpx.Response:
        self.writes.append((request.method, suffix))
        removed = self.removals.pop(suffix, None)
        if removed is not None:
            self.written.pop(removed, None)
        failures = self.delete_failures if request.method == "DELETE" else self.write_failures
        delayed = self.write_failures_after.get(suffix)
        if delayed is not None and request.method == "PUT":
            remaining, delayed_status = delayed
            if remaining <= 0:
                status_code = delayed_status
            else:
                self.write_failures_after[suffix] = (remaining - 1, delayed_status)
                status_code = None
        else:
            status_code = failures.get(suffix)
        refused_text = self.refused_text.get(suffix)
        if refused_text is not None and request.method == "PUT":
            sent = self._policy_xml(json.loads(request.content))
            if refused_text in sent:
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "code": "ValidationError",
                            "message": "One or more fields contain incorrect values:",
                        }
                    },
                )
        if status_code is not None:
            headers = {"Retry-After": "0"} if status_code == 429 else {}
            error = (self.write_errors.get(suffix) if request.method == "PUT" else None) or {
                "message": f"injected write {status_code}"
            }
            return httpx.Response(status_code, json={"error": error}, headers=headers)
        if request.method == "DELETE":
            if suffix.startswith("namedValues/") and self._named_value_in_use(suffix):
                # API Management won't delete a named value a policy still refers to.
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "code": "ValidationError",
                            "message": "The named value is referenced by one or more policies.",
                        }
                    },
                )
            expected = request.headers.get("If-Match")
            if suffix in self.written and expected not in {None, "*", self._etag(suffix)}:
                return httpx.Response(412, json={"error": {"message": "another version"}})
            existed = self.written.pop(suffix, None) is not None
            return httpx.Response(200 if existed else 204)
        try:
            body = json.loads(request.content) if request.content else {}
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        exact_create = (
            suffix.startswith("gateways/") and "/apis/" in suffix
        ) or suffix.startswith(("namedValues/mosaic-binding-", "namedValues/mosaic-proof-running"))
        status = 200
        if exact_create:
            if request.headers.get("If-None-Match") == "*" and suffix in self.written:
                return httpx.Response(412, json={"error": {"message": "already exists"}})
            status = self.create_outcomes.pop(suffix, 200 if suffix in self.written else 201)
            if status == 200 and suffix in self.written:
                return httpx.Response(status, json=self._written_resource(suffix))
        if self.rejects_dot_paths and _is_api(suffix):
            properties = body.get("properties")
            path = properties.get("path") if isinstance(properties, dict) else None
            if isinstance(path, str) and path.startswith("."):
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "code": "ValidationError",
                            "message": "Invalid value of the Web API URL suffix.",
                            "target": "path",
                        }
                    },
                )
        if suffix.startswith("namedValues/"):
            body = self._resolved_named_value(suffix, body)
        if suffix.startswith("policyFragments/"):
            return self._write_fragment(suffix, body)
        if suffix == "policies/policy" or suffix.endswith("/policies/policy"):
            refused = self._refused_policy(body)
            if refused is not None:
                return refused
        self._record_references(suffix, body)
        self.written[suffix] = body
        if suffix in self.async_writes:
            operation = f"{OPERATION_PREFIX}{len(self.writes)}"
            self.operation_polls[operation] = self.operation_polls.get(suffix, 1)
            self.operation_result[operation] = self.operation_result.get(suffix, "Succeeded")
            if suffix in self.operation_errors:
                self.operation_errors[operation] = self.operation_errors[suffix]
            return httpx.Response(
                202,
                json={},
                headers={
                    "Azure-AsyncOperation": f"https://management.azure.com{operation}",
                    "Retry-After": "0",
                },
            )
        return httpx.Response(status, json=self._written_resource(suffix))

    def _exists(self, suffix: str) -> bool:
        return suffix in self.written or suffix in STATIC_RESOURCES

    def _missing_named_value(self, xml: str) -> str | None:
        """The first named value a policy refers to that doesn't exist, as API Management checks."""

        return next(
            (
                name
                for name in _NAMED_VALUE_REFERENCE.findall(xml)
                if not self._exists(f"namedValues/{name}")
            ),
            None,
        )

    def _named_value_in_use(self, suffix: str) -> bool:
        name = suffix.split("/", 1)[1]
        return any(
            name in _NAMED_VALUE_REFERENCE.findall(self._policy_xml(body))
            for key, body in self.written.items()
            if key.startswith("policyFragments/") or key.endswith("policies/policy")
        )

    def _resolved_named_value(self, suffix: str, body: dict[str, Any]) -> dict[str, Any]:
        """Record, as API Management does, whether it could read a Key Vault reference's secret."""

        properties = body.get("properties")
        key_vault = properties.get("keyVault") if isinstance(properties, dict) else None
        if not isinstance(key_vault, dict):
            return body
        code = self.named_value_status.get(suffix.split("/", 1)[1], "Success")
        stored = json.loads(json.dumps(body))
        stored["properties"]["keyVault"]["lastStatus"] = {
            "code": code,
            "timeStampUtc": "2026-01-01T00:00:00Z",
        }
        return stored

    def _record_references(self, suffix: str, body: dict[str, Any]) -> None:
        """Note each resource this write names that does not exist yet."""

        parts = suffix.split("/")
        named = [f"{parts[0]}/{parts[1]}"] if len(parts) >= 4 else []
        if len(parts) == 4 and parts[0] == "products" and parts[2] == "apis":
            named.append(f"apis/{parts[3]}")
        properties = body.get("properties")
        properties = properties if isinstance(properties, dict) else {}
        value = properties.get("value")
        if isinstance(value, str):
            named.extend(f"backends/{m.group(2)}" for m in _BACKEND_REFERENCE.finditer(value))
            named.extend(
                f"policyFragments/{m.group(2)}" for m in _FRAGMENT_REFERENCE.finditer(value)
            )
            named.extend(f"namedValues/{name}" for name in _NAMED_VALUE_REFERENCE.findall(value))
        scope = properties.get("scope")
        if isinstance(scope, str) and scope.casefold().startswith(RESOURCE_ID.casefold()):
            named.append(scope[len(RESOURCE_ID) :].strip("/"))
        pool = properties.get("pool")
        services = pool.get("services") if isinstance(pool, dict) else None
        for service in services if isinstance(services, list) else []:
            member = service.get("id") if isinstance(service, dict) else None
            if isinstance(member, str) and member.casefold().startswith(RESOURCE_ID.casefold()):
                named.append(member[len(RESOURCE_ID) :].strip("/"))
        self.dangling_references.extend(
            (suffix, reference) for reference in named if not self._exists(reference)
        )

    @staticmethod
    def _policy_xml(body: dict[str, Any]) -> str:
        properties = body.get("properties")
        value = properties.get("value") if isinstance(properties, dict) else None
        return value if isinstance(value, str) else ""

    def _refused_policy(self, body: dict[str, Any]) -> httpx.Response | None:
        """Refuse a policy document API Management wouldn't save, as it does.

        That's one with an expression it can't parse, with two policies in its backend section, or
        that removes a header API Management keeps.

        A policy is validated as it is written, so the PUT itself fails with a ValidationError
        naming the element, and nothing is stored.
        """

        xml = self._policy_xml(body)
        refusal = (
            backend_section_error(xml) or removed_header_error(xml) or policy_expression_error(xml)
        )
        if refusal is None:
            missing = self._missing_named_value(self._policy_xml(body))
            if missing is None:
                return None
            return httpx.Response(
                400,
                json={
                    "error": {
                        "code": "ValidationError",
                        "message": f"Cannot find a property '{missing}'.",
                    }
                },
            )
        return httpx.Response(400, json={"error": _element_error(*refusal)})

    def _write_fragment(self, suffix: str, body: dict[str, Any]) -> httpx.Response:
        """Accept a policy fragment as API Management does, then validate it.

        API Management answers 201, or 200 when replacing, with only a Location header and checks
        the policy afterwards. A multi-statement expression Razor can't parse, a ``set-header`` that
        removes a header it keeps, or a ``set-backend-service`` naming a backend that does not
        exist, fails the operation: the Location poll reports ``Failed`` with the ValidationError
        Azure returns, and the new content is not stored. A failed create leaves no fragment, and a
        failed update leaves the previous one in place. A header's or a missing backend's error
        gives the line and column where the element's name starts.

        Microsoft documents that ``cache-lookup-value`` isn't supported in a fragment. The refusal
        here follows that page; its wording is this double's, not one a live gateway returned.
        """

        existed = self._exists(suffix)
        self._async_ids += 1
        async_id = f"{self._async_ids:024x}"
        xml = self._policy_xml(body)
        refusal = policy_expression_error(xml)
        missing = next(
            (
                match
                for match in _BACKEND_REFERENCE.finditer(xml)
                if not self._exists(f"backends/{match.group(2)}")
            ),
            None,
        )
        missing_named_value = self._missing_named_value(xml)
        if refusal is not None:
            # As the live gateway reported it: no element, line or detail, just Razor's reason.
            self.location_operations[async_id] = {
                "status": "Failed",
                "error": {
                    "code": "ValidationError",
                    "message": f"{_INVALID_FRAGMENT_EXPRESSION} {refusal[3]}",
                },
            }
        elif (kept := removed_header_error(xml)) is not None:
            self.location_operations[async_id] = {
                "status": "Failed",
                "error": _element_error(*kept),
            }
        elif "<cache-lookup-value" in xml:
            self.location_operations[async_id] = {
                "status": "Failed",
                "error": {
                    "code": "ValidationError",
                    "message": "'cache-lookup-value' is not supported in a policy fragment.",
                },
            }
        elif missing_named_value is not None:
            self.dangling_references.append((suffix, f"namedValues/{missing_named_value}"))
            self.location_operations[async_id] = {
                "status": "Failed",
                "error": {
                    "code": "ValidationError",
                    "message": f"Cannot find a property '{missing_named_value}'.",
                },
            }
        elif missing is None:
            self._record_references(suffix, body)
            self.written[suffix] = body
            self.location_operations[async_id] = self._written_resource(suffix)
        else:
            backend = missing.group(2)
            self.dangling_references.append((suffix, f"backends/{backend}"))
            line = xml.count("\n", 0, missing.start()) + 1
            column = missing.start() - (xml.rfind("\n", 0, missing.start()) + 1) + 2
            self.location_operations[async_id] = {
                "status": "Failed",
                "error": _element_error(
                    "set-backend-service",
                    line,
                    column,
                    f"Backend with id '{backend}' could not be found.",
                ),
            }
        return httpx.Response(
            200 if existed else 201,
            json={"name": suffix.rsplit("/", 1)[-1], **body},
            headers={
                "Location": (
                    f"https://management.azure.com{RESOURCE_ID}/{suffix}"
                    f"?api-version={STABLE_API_VERSION}&azure-asyncId={async_id}"
                    "&format=rawxml"
                )
            },
        )

    def _location_poll(self, async_id: str) -> httpx.Response:
        body = self.location_operations.get(async_id)
        if body is None:
            return httpx.Response(404, json={"error": {"message": "operation not found"}})
        return httpx.Response(200, json=body)

    def _operation(self, path: str) -> httpx.Response:
        remaining = self.operation_polls.get(path, 0)
        if remaining > 0:
            self.operation_polls[path] = remaining - 1
            return httpx.Response(
                200, json={"status": "InProgress"}, headers={"Retry-After": "0"}
            )
        body: dict[str, Any] = {"status": self.operation_result.get(path, "Succeeded")}
        if path in self.operation_errors:
            body["error"] = self.operation_errors[path]
        return httpx.Response(200, json=body)

    def _route(
        self,
        suffix: str,
        page: str | None,
        api_filter: str | None,
    ) -> httpx.Response:
        if suffix == "":
            if self.service_status != 200:
                return httpx.Response(
                    self.service_status, json={"error": {"message": "denied"}}
                )
            return httpx.Response(200, json=self._service())
        if suffix == "providers/Microsoft.Authorization/permissions":
            if self.permissions_status != 200:
                return httpx.Response(
                    self.permissions_status, json={"error": {"message": "denied"}}
                )
            return httpx.Response(200, json={"value": self.permissions})
        if suffix == "gateways":
            return self._collection([
                self._written_resource(key)
                for key in sorted(self.written)
                if key.startswith("gateways/") and key.count("/") == 1
            ])
        if suffix == "apis":
            if api_filter and "mcp" in api_filter:
                return self._collection(self._mcp_servers())
            return self._paged_apis(page)

        routes = {
            "policies/policy": lambda: (
                httpx.Response(404, json={"error": {"message": "policy not found"}})
                if self.service_policy is None
                else self._policy(self.service_policy)
            ),
            "apis/chat-api": lambda: httpx.Response(200, json=self._api_definitions()[0]),
            "apis/chat-api/operations": lambda: self._collection(self._chat_operations()),
            "apis/chat-api/policies/policy": lambda: self._policy(CHAT_API_POLICY),
            "apis/echo-api": lambda: httpx.Response(200, json=self._api_definitions()[1]),
            "apis/echo-api/operations": lambda: self._collection(self._echo_operations()),
            "apis/echo-api/policies/policy": lambda: httpx.Response(
                404, json={"error": {"message": "policy not found"}}
            ),
            "apis/orders-mcp/tools": lambda: self._collection(self._mcp_tools()),
            "apis/weather-mcp/tools": lambda: self._collection([]),
            "products": lambda: self._collection(self._products()),
            "products/gold/apis": lambda: self._collection(
                [{"name": "chat-api", "properties": {}}]
            ),
            "products/gold/policies/policy": lambda: self._policy(GLOBAL_POLICY),
            "subscriptions": lambda: self._collection(self._subscriptions()),
            "users": lambda: self._collection(self._users()),
            "groups": lambda: self._collection(self._groups()),
            "groups/developers/users": lambda: self._collection(
                [{"name": "user-ada", "properties": {}}]
            ),
            "backends": lambda: self._collection([*self._backends(), *self.extra_backends]),
            "namedValues": lambda: self._collection(self._named_values()),
            # The settings for all APIs. A test adds them as ``written["diagnostics/<name>"]``.
            "diagnostics": lambda: self._collection([
                self._written_resource(key)
                for key in sorted(self.written)
                if key.startswith("diagnostics/")
            ]),
            "policyFragments": lambda: self._collection(
                [{"name": "mosaic-rate-standard", "properties": {"description": "MOSAIC"}}]
            ),
            "policyFragments/mosaic-rate-standard": lambda: self._policy(MOSAIC_FRAGMENT),
        }
        route = routes.get(suffix)
        if route is None:
            extra = self._extra_api_route(suffix)
            if extra is not None:
                return extra
            return httpx.Response(404, json={"error": {"message": f"no route for {suffix}"}})
        return route()

    def _extra_api_route(self, suffix: str) -> httpx.Response | None:
        for definition, operations, policy in self.extra_apis:
            prefix = f"apis/{definition['name']}"
            if suffix == prefix:
                return httpx.Response(200, json=definition)
            if suffix == f"{prefix}/operations":
                return self._collection(operations)
            if suffix == f"{prefix}/policies/policy":
                if policy is None:
                    return httpx.Response(404, json={"error": {"message": "policy not found"}})
                return self._policy(policy)
        return None

    @staticmethod
    def _collection(values: list[dict[str, Any]]) -> httpx.Response:
        return httpx.Response(200, json={"value": values})

    @staticmethod
    def _policy(xml: str) -> httpx.Response:
        return httpx.Response(200, json={"properties": {"value": xml, "format": "rawxml"}})

    def _service(self) -> dict[str, Any]:
        properties: dict[str, Any] = {
            "provisioningState": "Succeeded",
            "gatewayUrl": f"https://{SERVICE_NAME}.azure-api.net",
            "publicIPAddresses": list(self.public_ip_addresses),
        }
        if self.virtual_network_type is not None:
            properties["virtualNetworkType"] = self.virtual_network_type
        if self.outbound_public_ip_addresses:
            properties["outboundPublicIPAddresses"] = list(self.outbound_public_ip_addresses)
        if self.additional_locations:
            properties["additionalLocations"] = list(self.additional_locations)
        service: dict[str, Any] = {
            "name": SERVICE_NAME,
            "location": "eastus2",
            "properties": properties,
        }
        if self.sku_name is not None:
            service["sku"] = {"name": self.sku_name, "capacity": 1}
        if self.identity is not None:
            service["identity"] = self.identity
        if self.tags is not None:
            service["tags"] = self.tags
        return service

    def _paged_apis(self, page: str | None) -> httpx.Response:
        chat, echo, mcp = self._api_definitions()
        if page is None:
            return httpx.Response(
                200,
                json={
                    "value": [chat],
                    "nextLink": (
                        f"https://management.azure.com{RESOURCE_ID}/apis"
                        "?api-version=2024-05-01&page=2"
                    ),
                },
            )
        return httpx.Response(
            200,
            json={
                "value": [
                    echo,
                    mcp,
                    *(api for api, _, _ in self.extra_apis),
                    *(
                        self._written_resource(suffix)
                        for suffix in sorted(self.written)
                        if _is_api(suffix)
                    ),
                ]
            },
        )

    @staticmethod
    def _api_definitions() -> list[dict[str, Any]]:
        return [
            {
                "name": "chat-api",
                "properties": {
                    "displayName": "Chat completions",
                    "path": "openai",
                    "protocols": ["https"],
                    "serviceUrl": "https://contoso.openai.azure.com/openai",
                    "apiRevision": "1",
                    "isCurrent": True,
                    "subscriptionRequired": True,
                },
            },
            {
                "name": "echo-api",
                "properties": {
                    "displayName": "Echo",
                    "path": "echo",
                    "protocols": ["https"],
                    "serviceUrl": "https://echo.contoso.com",
                    "apiRevision": "1",
                    "isCurrent": True,
                    "subscriptionRequired": True,
                },
            },
            {
                # An MCP server also appears in an unfiltered API listing. It must not be
                # collected as an ordinary API, or one resource shows up twice.
                "name": "orders-mcp",
                "properties": {
                    "type": "mcp",
                    "displayName": "Orders MCP",
                    "path": "orders-mcp",
                    "protocols": ["https"],
                    "isCurrent": True,
                    "subscriptionRequired": True,
                },
            },
        ]

    @staticmethod
    def _mcp_servers() -> list[dict[str, Any]]:
        return [
            {
                "name": "orders-mcp",
                "properties": {
                    "type": "mcp",
                    "displayName": "Orders MCP",
                    "path": "orders-mcp",
                    "protocols": ["https"],
                    "subscriptionRequired": True,
                },
            },
            {
                "name": "weather-mcp",
                "properties": {
                    "type": "mcp",
                    "displayName": "Weather MCP",
                    "path": "weather-mcp",
                    "protocols": ["https"],
                    "serviceUrl": "https://mcp.contoso.com?code=PassthroughSecret",
                    "subscriptionRequired": False,
                    "mcpProperties": {
                        "transportType": "sse",
                        "endpoints": [
                            {"name": "sse", "uriTemplate": "/sse"},
                            {"name": "message", "uriTemplate": "/messages"},
                        ],
                    },
                },
            },
        ]

    @staticmethod
    def _mcp_tools() -> list[dict[str, Any]]:
        return [
            {
                "name": "listOrders",
                "properties": {
                    "displayName": "listOrders",
                    "description": "List all orders for a customer",
                    "operationId": f"{RESOURCE_ID}/apis/echo-api/operations/get-echo",
                },
            }
        ]

    @staticmethod
    def _chat_operations() -> list[dict[str, Any]]:
        return [
            {
                "name": "chat-completions",
                "properties": {
                    "displayName": "Create chat completion",
                    "method": "POST",
                    "urlTemplate": "/deployments/{deployment}/chat/completions",
                },
            }
        ]

    @staticmethod
    def _echo_operations() -> list[dict[str, Any]]:
        return [
            {
                "name": "get-echo",
                "properties": {
                    "displayName": "Echo it back",
                    "method": "GET",
                    "urlTemplate": "/resource",
                },
            }
        ]

    @staticmethod
    def _products() -> list[dict[str, Any]]:
        return [
            {
                "name": "gold",
                "properties": {
                    "displayName": "Gold tier",
                    "description": "High volume access",
                    "state": "published",
                    "subscriptionRequired": True,
                    "approvalRequired": True,
                    "subscriptionsLimit": 10,
                },
            }
        ]

    @staticmethod
    def _subscriptions() -> list[dict[str, Any]]:
        return [
            {
                "name": "sub-ada",
                "properties": {
                    "displayName": "Ada research",
                    "scope": f"{RESOURCE_ID}/products/gold",
                    "state": "active",
                    "ownerId": f"{RESOURCE_ID}/users/user-ada",
                    "createdDate": "2026-01-15T10:30:00Z",
                },
            }
        ]

    @staticmethod
    def _users() -> list[dict[str, Any]]:
        return [
            {
                "name": "user-ada",
                "properties": {
                    "firstName": "Ada",
                    "lastName": "Lovelace",
                    "email": "ada@contoso.com",
                    "state": "active",
                    "identities": [
                        {"provider": "Aad", "id": "11111111-2222-3333-4444-555555555555"}
                    ],
                },
            }
        ]

    @staticmethod
    def _groups() -> list[dict[str, Any]]:
        return [
            {
                "name": "developers",
                "properties": {
                    "displayName": "Developers",
                    "type": "system",
                    "builtIn": True,
                },
            }
        ]

    @staticmethod
    def _backends() -> list[dict[str, Any]]:
        return [
            {
                "name": "foundry-pool",
                "properties": {
                    "title": "Foundry pool",
                    "url": "https://contoso.openai.azure.com/openai?sig=SasTokenSecret",
                    "protocol": "http",
                },
            }
        ]

    @staticmethod
    def _named_values() -> list[dict[str, Any]]:
        return [
            {
                "name": "openai-primary-key",
                "properties": {
                    "displayName": "openai-primary-key",
                    "secret": True,
                    "value": "sk-live-should-never-be-stored",
                    "tags": ["ai"],
                    "keyVault": {
                        "secretIdentifier": "https://kv-contoso.vault.azure.net/secrets/openai"
                    },
                },
            }
        ]


def build_client(fake: FakeApim, **kwargs: Any) -> tuple[httpx.AsyncClient, FakeCredential]:
    transport = httpx.MockTransport(fake.handler)
    return httpx.AsyncClient(transport=transport, **kwargs), FakeCredential()
