"""What a self-hosted gateway's policy adds so MOSAIC can count its calls.

A self-hosted gateway sends no resource logs, so everything MOSAIC knows about a call has to be in
the telemetry its policy writes. Three things are added to the policy the managed gateway gets,
which is otherwise unchanged:

- each attribution and denial trace also names the call, its API, and the gateway that served it,
  with the API Management service it belongs to;
- an outcome trace, as the call ends, says how it was answered and how long it took;
- the token metric also names the grant, the API and the gateway.

``integrations/loganalytics/runtime_kql.py`` reads them. The dimensions are named there and the
traces' keys in ``trace_keys.py``, so the two can't drift apart.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

from mosaic_api.integrations.loganalytics.runtime_kql import (
    API_DIMENSION,
    GRANT_DIMENSION,
    OUTCOME_TRACE_PREFIX,
    SERVED_BY_DIMENSION,
)
from mosaic_api.integrations.trace_keys import (
    API_KEY,
    CALL_KEY,
    SERVED_BY_KEY,
    trace_pairs,
)

# The kinds of trace that name a call. The outcome trace is written here with the same keys.
_PLACED = ("mosaic-attribution v=1", "mosaic-deny v=1")
# When the gateway finished its own inbound work, in milliseconds since the call began.
_FORWARDED_AT = "mosaic-forwarded-at"
_GRANT = '(string)context.Variables["mosaic-grant"]'
# A refusal can come before the gateway is known to be the right one, and an expression that throws
# would turn that refusal into a server error, so nothing here assumes the gateway or a response.
_SERVED_BY = '(context.Deployment.Gateway == null ? "" : context.Deployment.Gateway.Id)'
_STATUS = '(context.Response == null ? "" : context.Response.StatusCode.ToString())'
_ELAPSED = "((int)context.Elapsed.TotalMilliseconds)"
_BACKEND_TIME = (
    f'(context.Variables.ContainsKey("{_FORWARDED_AT}") ? '
    f'({_ELAPSED} - (int)context.Variables["{_FORWARDED_AT}"]).ToString() : "")'
)
_ERROR_SOURCE = (
    '(context.LastError == null || context.LastError.Source == null ? "" : '
    'context.LastError.Source.Replace(" ", "-"))'
)


def _literal(value: str) -> str:
    # As access_policy._literal: braces are escaped so APIM can't read a named-value reference.
    return json.dumps(value, ensure_ascii=True).replace("{", r"\u007b").replace("}", r"\u007d")


def _service(gateway_id: str) -> str:
    # Two services can each have a gateway of the same name and report to one resource.
    return f"{gateway_id.lower()}/"


def _place(api_name: str, gateway_id: str) -> str:
    """The C# text that names a call, its API and its gateway at the end of a trace message."""

    names = f" {API_KEY}={api_name.lower()} {SERVED_BY_KEY}={_service(gateway_id)}"
    return (
        f'" {CALL_KEY}=" + context.RequestId.ToString()'
        f" + {_literal(names)} + {_SERVED_BY}"
    )


def place_traces(document: ET.Element, api_name: str, gateway_id: str) -> None:
    """Name the call, API and gateway in each of a document's attribution and denial traces."""

    for message in document.iterfind(".//trace/message"):
        text = message.text or ""
        if not any(prefix in text for prefix in _PLACED):
            continue
        # A message is either one C# expression or plain text.
        said = text[2:-1] if text.startswith("@(") else _literal(text)
        message.text = f"@({said} + {_place(api_name, gateway_id)})"


def _outcome(place: str, status: str, backend_status: str, error: str) -> ET.Element:
    trace = ET.Element("trace", {"source": "mosaic", "severity": "information"})
    ET.SubElement(trace, "message").text = "@(" + " + ".join([
        f'"{OUTCOME_TRACE_PREFIX}"',
        place,
        *trace_pairs("outcome", [
            ("s", status),
            ("b", backend_status),
            ("t", f"{_ELAPSED}.ToString()"),
            ("d", _BACKEND_TIME),
            ("e", error),
        ]),
    ]) + ")"
    return trace


def add_outcome_traces(api_policy: ET.Element, api_name: str, gateway_id: str) -> None:
    """Record how each call was answered: as its response leaves, or when an error ends it.

    A call MOSAIC refuses never gets here, because ``return-response`` ends it. Its denial trace
    already says how it was answered. A response the policy replaces on its way out ends the call
    the same way, so its outcome is recorded just before, with the status the caller will get.
    Only the status and the clock are read. Touching the body would make the gateway buffer a
    streamed response.
    """

    inbound = api_policy.find("inbound")
    if inbound is None:
        raise ValueError("The API policy has no inbound section")
    ET.SubElement(inbound, "set-variable", {"name": _FORWARDED_AT, "value": f"@({_ELAPSED})"})
    place = _place(api_name, gateway_id)
    for section, backend_status, error in (
        # What the backend answered is only known where its response is being passed on.
        ("outbound", _STATUS, _literal("")),
        ("on-error", _literal(""), _ERROR_SOURCE),
    ):
        parent = api_policy.find(section)
        if parent is None:
            raise ValueError(f"The API policy has no {section} section")
        for step in list(parent.iter()):
            for index, child in enumerate(list(step)):
                if child.tag != "return-response":
                    continue
                status = child.find("set-status")
                if status is None:
                    raise ValueError(f"A response replaced in {section} names no status")
                step.insert(
                    index, _outcome(place, _literal(status.attrib["code"]), backend_status, error)
                )
                # Nothing after it runs.
                break
        parent.append(_outcome(place, _STATUS, backend_status, error))


def add_token_dimensions(metric: ET.Element, api_name: str, gateway_id: str) -> None:
    """Split a model API's token metric by grant, API and gateway.

    With the publication and the deployment, that's the five dimensions API Management allows.
    """

    for name, value in (
        (GRANT_DIMENSION, f"@({_GRANT})"),
        (API_DIMENSION, f"@({_literal(api_name.lower())})"),
        (SERVED_BY_DIMENSION, f"@({_literal(_service(gateway_id))} + {_SERVED_BY})"),
    ):
        ET.SubElement(metric, "dimension", {"name": name, "value": value})
