"""Capture the README screenshots of MOSAIC from a fictional, locally seeded estate.

Starts the demo API (:mod:`scripts.screenshots.demo_api`) and both single-page apps, drives them
with Playwright, blurs anything that looks like an endpoint, identifier, address, or secret, and
writes PNGs to ``docs/images/screenshots``. Run it from the repository root; see
``docs/screenshots.md`` for the workflow::

    uv run --with "playwright>=1.58,<2" \\
        python -m scripts.screenshots.capture
"""

import argparse
import contextlib
import io
import json
import re
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import httpx
from PIL import Image, ImageFilter
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, Route, sync_playwright
from playwright.sync_api import Request as BrowserRequest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from scripts.screenshots.demo_api import (
    COST_CENTERS,
    EXTRA_DIRECTORY_OBJECTS,
    GROUPS,
    PARTNER_FOUNDRY_DEMO_KEY,
    PARTNER_FOUNDRY_URL,
    PEOPLE,
    SENSITIVE_LITERALS,
)
from scripts.screenshots.selectors import grant_option_matches

REPO_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = REPO_ROOT / "docs" / "images" / "screenshots"

App = Literal["console", "portal"]
Theme = Literal["light", "dark"]
Action = Callable[[Page], None]

# Resource, account, and host names from the demo estate. The patterns below catch the generic
# shapes; these catch the bare names wherever the UI shows them on their own.
RESOURCE_NAMES = [
    "Field Lab APIM",
    "field-lab-apim",
    "plant-edge",
    *(person.label for person in PEOPLE),
    *(person.label.lower().replace(" ", "-") for person in PEOPLE),
    "jordan-rowan",
    "Pradeep G.",
    *(person.display_name for person in EXTRA_DIRECTORY_OBJECTS),
    *(name for name, _description, _members in GROUPS),
    *(f"Contoso {code} access" for code, *_rest in COST_CENTERS),
    *(f"{name} members" for _code, name, *_rest in COST_CENTERS),
    "Contoso RAI-620 access",
    "Contoso AI Gateway",
    "Contoso Government Gateway",
    "Contoso Government Azure OpenAI",
    "Government Docs Search",
    "contoso-government-docs",
    "Contoso AI Dev Gateway",
    "Partner Gateway",
    "Contoso AI Foundry",
    "Contoso AI Foundry North Central",
    "Contoso AI Foundry West",
    "Contoso Azure OpenAI",
    "Contoso AI Lab",
    "Contoso Claude",
    "Fabrikam partner Foundry",
    "Contoso Docs Search",
    "IT Service Desk",
    "Sales CRM",
    "Docs search MCP",
    "Docs MCP",
    "Orders MCP",
    "contoso-docs",
    "contoso-servicedesk",
    "contoso-crm",
    "mosaic-mcp-metadata",
    "mosaic-blocked-cost-centers",
    "mosaic-blocked-people-1",
    "mosaic-blocked-people-2",
    "mosaic-blocked-people-3",
    "mosaic-blocked-people-4",
    "ai-starter",
    "ai-premium",
    "apim-contoso-dev",
    "apim-contoso-ai-dev",
    "apim-contoso-partners",
    "rg-contoso-dev",
    "rg-contoso-ai-dev",
    "rg-contoso-partners",
    "rg-contoso-ai",
    "contoso-aoai",
    "contoso-evidence-lab",
    "contoso-gpt-41-eval",
    # Longer names first, so a suffix of a regional account's name is never left showing.
    "contoso-foundry-ncus",
    "contoso-foundry-west",
    "contoso-foundry",
    "contoso-safety",
    "kv-contoso-ai",
    "kv-contoso-management",
    "MOSAIC notification sender",
    "contoso-notifications",
    "Platform operations",
    "Workflow requiring attention",
    "apim-contoso-gov",
    "contoso-gov-aoai",
    "rg-contoso-gov",
    "fabrikam-foundry",
    "partner-models",
    "log-contoso-ai",
    "api://contoso-servicedesk",
    "Contoso Docs Search",
    "Docs search MCP",
    "Orders MCP",
    "IT service desk MCP",
    "Fictional Bedrock East",
    "Fictional Bedrock West",
    "Fictional Claude release",
    "Plant vLLM",
    "Claude research",
    "Claude for Government",
]

# JavaScript regular expressions, matched case-insensitively against every visible text node and
# form value. Anything they match is blurred in the saved image.
REDACTION_PATTERNS = [
    # GUIDs: tenant, subscription, object, principal, and client IDs.
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    # Email addresses.
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
    # URLs and URIs, including api:// audiences.
    r"\b(?:https?|api|wss?|mosaic|s3)://[^\s\"'<>]+",
    # Billing account/role identifiers and truncated content fingerprints.
    r"\barn:aws(?:-[a-z-]+)?:[^\s\"'<>]+",
    r"\b\d{12}\b",
    r"\b[0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6}\b",
    r"\b[0-9a-f]{16}\b",
    # Application Insights resources, by the prefix the demo names them with.
    r"\bappi-[a-z0-9-]+\b",
    # Azure resource IDs.
    r"/subscriptions/[^\s\"'<>]+",
    # Bare hostnames of the services MOSAIC talks to.
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:azure-api\.net|openai\.azure\.com|"
    r"cognitiveservices\.azure\.com|services\.ai\.azure\.com|vault\.azure\.net|contoso\.com|"
    r"azure-api\.us|openai\.azure\.us|cognitiveservices\.azure\.us|"
    r"vault\.usgovcloudapi\.net|"
    r"logic\.azure\.com|api\.powerplatform\.com|graph\.microsoft\.com|"
    r"graph\.microsoft\.us|trafficmanager\.net)\b(?::\d{2,5})?",
    r"\b(?:graph\.microsoft\.(?:com|us)|dod-graph\.microsoft\.us|"
    r"microsoftgraph\.chinacloudapi\.cn)\b",
    r"\bapi\.anthropic\.com\b",
    # Rule, workspace and service account IDs from the Claude Console.
    r"\b(?:fdrl|wrkspc|svac)_[a-z0-9]+\b",
    # Identity provider and service account IDs from OpenAI.
    r"\b(?:wip|svc_acct)_[a-z0-9]+\b",
    r"\b(?:[a-z]{2}\.)?api\.openai\.com\b",
    r"\bbedrock-(?:mantle\.[a-z0-9-]+\.api\.aws|runtime\.[a-z0-9-]+\.amazonaws\.com)\b",
    r"//iam\.googleapis\.com/[^\s\"'<>]+",
    r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.googleapis\.com\b",
    r"\bfictional-vertex-project\b",
    r"\bfictional-bedrock-keys\b",
    r"\bFictional (?:Vertex US|Gemini review)\b",
    r"\bfictional-vertex-us[a-z0-9._/-]*\b",
    r"\bFictional (?:compatible provider|chat release)\b",
    r"\bfictional-compatible-provider[a-z0-9._/-]*",
    # IPv4 addresses, such as gateway egress addresses.
    r"\b\d{1,3}(?:\.\d{1,3}){3}\b",
    # MOSAIC record IDs and the APIM names derived from them, such as modelApi_<32 hex>,
    # gateway_<32 hex>, and mosaic-grant-<32 hex>.
    r"\b[a-z][\w-]*?[_-][0-9a-f]{24,}\b",
    r"\bmosaic[-/](?:contoso|mcp|pool)-[a-z0-9-]+\b",
    r"\b[0-9a-f]{24,}\b",
    # The demo's placeholder keys and tokens.
    r"\bdemo[0-9a-z-]*(?:key|secret|token)[0-9a-z-]*\b",
]

# Pixels added around each blurred region, so anti-aliased glyph edges are covered too.
BLUR_PADDING = 3

FIND_SENSITIVE_TEXT = """
({literals, patterns, padding}) => {
  const expressions = patterns.map((source) => new RegExp(source, 'gi'))
  const needles = literals.map((literal) => literal.toLowerCase())
  const rects = []
  // An open modal dialog covers the page behind it. Regions found on that page are cut back to
  // the parts still visible around the dialog, so their blur doesn't smear over its content. The
  // cut leaves room for the padding the blur adds to each region.
  const dialogs = [...document.querySelectorAll('[role="dialog"], [role="alertdialog"]')]
    .filter((dialog) => dialog.getAttribute('aria-modal') === 'true')
    .filter((dialog) => dialog.getClientRects().length > 0)
    .map((dialog) => {
      const box = dialog.getBoundingClientRect()
      return {
        element: dialog,
        left: box.left - padding,
        top: box.top - padding,
        right: box.right + padding,
        bottom: box.bottom + padding,
      }
    })
  // A fixed or sticky bar, such as each app's top bar, paints over the page scrolled beneath it.
  // A region it hides is cut back as one behind a dialog is, but only where the bar is opaque and
  // really on top at that spot, so text it doesn't hide is still blurred. The frosted top bar
  // counts too: its backdrop blur is at least as strong as the blur applied here, so text
  // beneath it is already unreadable, and blurring it again would only smear the bar.
  const opaque = (style) => {
    if (style.visibility !== 'visible' || Number(style.opacity) < 0.99) return false
    const frost = style.backdropFilter.match(/blur\\((\\d+(?:\\.\\d+)?)px\\)/)
    if (frost && Number(frost[1]) >= 16) return true
    const match = style.backgroundColor.match(/^rgba?\\(([^)]*)\\)$/)
    if (!match) return false
    const channels = match[1].split(/[\\s,/]+/).filter(Boolean)
    return channels.length === 3 || (channels.length === 4 && Number(channels[3]) >= 0.99)
  }
  const bars = [...document.body.querySelectorAll('*')]
    .filter((element) => {
      const style = getComputedStyle(element)
      return (style.position === 'fixed' || style.position === 'sticky') && opaque(style)
    })
    .filter((element) => element.getClientRects().length > 0)
    .map((element) => {
      const box = element.getBoundingClientRect()
      return {
        element,
        box,
        left: box.left - padding,
        top: box.top - padding,
        right: box.right + padding,
        bottom: box.bottom + padding,
      }
    })
  const hiddenBy = (piece, bar) => {
    const left = Math.max(piece.x, bar.box.left)
    const right = Math.min(piece.x + piece.width, bar.box.right)
    const top = Math.max(piece.y, bar.box.top)
    const bottom = Math.min(piece.y + piece.height, bar.box.bottom)
    if (right <= left || bottom <= top) return false
    const topmost = document.elementFromPoint((left + right) / 2, (top + bottom) / 2)
    return topmost !== null && bar.element.contains(topmost)
  }
  const around = (piece, cover) => {
    const right = piece.x + piece.width
    const bottom = piece.y + piece.height
    const apart = right <= cover.left || piece.x >= cover.right
      || bottom <= cover.top || piece.y >= cover.bottom
    if (apart) {
      return [piece]
    }
    const pieces = []
    if (piece.y < cover.top) {
      pieces.push({x: piece.x, y: piece.y, width: piece.width, height: cover.top - piece.y})
    }
    if (bottom > cover.bottom) {
      pieces.push({x: piece.x, y: cover.bottom, width: piece.width, height: bottom - cover.bottom})
    }
    const top = Math.max(piece.y, cover.top)
    const height = Math.min(bottom, cover.bottom) - top
    if (piece.x < cover.left) {
      pieces.push({x: piece.x, y: top, width: cover.left - piece.x, height})
    }
    if (right > cover.right) {
      pieces.push({x: cover.right, y: top, width: right - cover.right, height})
    }
    return pieces
  }
  const keep = (rect, owner) => {
    // A box with no area paints nothing, and its padded blur would only smear its neighbours.
    if (rect.width <= 0 || rect.height <= 0) return
    let pieces = [{x: rect.left, y: rect.top, width: rect.width, height: rect.height}]
    for (const dialog of dialogs) {
      if (!dialog.element.contains(owner)) {
        pieces = pieces.flatMap((piece) => around(piece, dialog))
      }
    }
    for (const bar of bars) {
      if (!bar.element.contains(owner)) {
        pieces = pieces.flatMap((piece) => (hiddenBy(piece, bar) ? around(piece, bar) : [piece]))
      }
    }
    for (const piece of pieces) {
      if (piece.width > 0 && piece.height > 0) rects.push(piece)
    }
  }
  // A closed <details> paints only its summary, yet the browser still reports boxes for the rest
  // of its content. Blurring those smears whatever sits beneath the summary.
  const collapsed = (element) => {
    for (
      let details = element.closest('details:not([open])');
      details;
      details = details.parentElement ? details.parentElement.closest('details:not([open])') : null
    ) {
      const summary = details.querySelector(':scope > summary')
      if (!summary || !summary.contains(element)) return true
    }
    return false
  }
  const spans = (text) => {
    const found = []
    const lower = text.toLowerCase()
    for (const needle of needles) {
      let from = lower.indexOf(needle)
      while (from !== -1) {
        found.push([from, from + needle.length])
        from = lower.indexOf(needle, from + needle.length)
      }
    }
    for (const expression of expressions) {
      expression.lastIndex = 0
      let match
      while ((match = expression.exec(text)) !== null) {
        if (match[0].length === 0) {
          expression.lastIndex += 1
          continue
        }
        found.push([match.index, match.index + match[0].length])
      }
    }
    return found
  }
  for (const element of document.querySelectorAll('.resource-offering')) {
    if (collapsed(element)) continue
    const range = document.createRange()
    range.selectNodeContents(element)
    for (const rect of range.getClientRects()) keep(rect, element)
  }
  for (const element of document.querySelectorAll(
    '[data-deployment-account], [data-deployment-identifier]'
  )) {
    if (!collapsed(element)) keep(element.getBoundingClientRect(), element)
  }
  // Runtime values may be placeholders rather than GUIDs or names from the seeded directory.
  const privateRuntimeLabels = ['Administrator context', 'Tenant ID', 'API base URL']
  for (const label of document.querySelectorAll('dt')) {
    if (!privateRuntimeLabels.includes(label.textContent.trim())) {
      continue
    }
    for (const value of label.parentElement.querySelectorAll(':scope > dd')) {
      if (collapsed(value)) continue
      const range = document.createRange()
      range.selectNodeContents(value)
      for (const rect of range.getClientRects()) keep(rect, value)
    }
  }
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const text = node.nodeValue
    if (!text || !text.trim() || !node.parentElement || collapsed(node.parentElement)) continue
    for (const [start, end] of spans(text)) {
      const range = document.createRange()
      range.setStart(node, start)
      range.setEnd(node, end)
      for (const rect of range.getClientRects()) keep(rect, node.parentElement)
    }
  }
  for (const field of document.querySelectorAll('input, textarea')) {
    if (collapsed(field)) continue
    const text = field.value || field.placeholder
    if (text && spans(text).length > 0) keep(field.getBoundingClientRect(), field)
  }
  // A closed select shows its chosen option without a text node that has a layout box.
  for (const field of document.querySelectorAll('select')) {
    if (collapsed(field)) continue
    const text = field.selectedOptions[0]?.text
    if (text && spans(text).length > 0) keep(field.getBoundingClientRect(), field)
  }
  for (const avatar of document.querySelectorAll('.identity-avatar-user, .topbar-avatar')) {
    if (avatar.getClientRects().length > 0 && !collapsed(avatar)) {
      keep(avatar.getBoundingClientRect(), avatar)
    }
  }
  return rects
}
"""


@dataclass(frozen=True)
class Shot:
    """One screenshot: where it is, how to reach the state it shows, and how big it is."""

    name: str
    app: App
    path: str
    theme: Theme
    ready: str
    actions: Sequence[Action] = field(default_factory=tuple)
    height: int = 900
    width: int = 1440
    console_access: bool = False
    delegated_reviewer: bool = False


class CaptureError(RuntimeError):
    """A shot could not reach the state it shows; its unredacted page is kept for debugging."""


def _visible_text(page: Page, text: str) -> Locator:
    return page.get_by_text(text, exact=False).filter(visible=True).first


def click_tab(name: str) -> Action:
    def act(page: Page) -> None:
        page.get_by_role("tab", name=name, exact=True).or_(
            page.get_by_role("button", name=name, exact=True)
        ).filter(visible=True).first.click()

    return act


def click_button(name: str | re.Pattern[str]) -> Action:
    def act(page: Page) -> None:
        page.get_by_role("button", name=name).filter(visible=True).first.click()

    return act


def _fictional_edge(page: Page) -> None:
    api = page.evaluate("window.__MOSAIC_CONFIG__.apiBaseUrl")
    if not isinstance(api, str) or not re.fullmatch(r"http://127\.0\.0\.1:\d+", api):
        raise CaptureError("Self-hosted captures require the local fictional API.")
    parent = page.request.post(f"{api}/_demo/self-hosted-parent")
    if not parent.ok:
        raise CaptureError("The fictional APIM parent was not available.")
    parent_id = parent.json()["id"]
    path = f"{api}/api/v1/gateways/{parent_id}/self-hosted"
    existing = page.request.get(path)
    if not existing.ok:
        raise CaptureError("The fictional runtime registry could not be read.")
    if not existing.json():
        registered = page.request.post(path, data={
            "gatewayName": "plant-edge",
            "ingressOrigin": "https://plant.edge.example.test",
            "imageVersion": "2.13.2",
            "imageDigest": f"sha256:{'a' * 64}",
        })
        if not registered.ok:
            raise CaptureError("The fictional existing gateway could not be registered.")
    page.reload()
    _settle(page)


def open_claude_month(page: Page) -> None:
    """Add the fictional month of Anthropic's figures, and open its review at the comparison."""

    api = page.evaluate("window.__MOSAIC_CONFIG__.apiBaseUrl")
    if not isinstance(api, str) or not re.fullmatch(r"http://127\.0\.0\.1:\d+", api):
        raise CaptureError("The Anthropic month requires the local fictional API.")
    if not page.request.post(f"{api}/_demo/claude-month").ok:
        raise CaptureError("The fictional month of Anthropic's figures was not available.")
    page.reload()
    _settle(page)
    runs = page.get_by_role("table", name="Billing runs", exact=True)
    runs.get_by_role("row").filter(has_text="anthropic-").get_by_role(
        "button", name="Review & publish", exact=True
    ).click()
    page.get_by_role("list", name=re.compile("figures beside MOSAIC")).wait_for()
    # The figures of the model whose cached tokens explain its difference, as someone would open.
    page.get_by_label("Figures for claude-sonnet-5-5", exact=True).click()


def fill_anthropic_billing(page: Page) -> None:
    """Fill Anthropic's billing page with fictional settings, and never create the connection."""

    click_button("New billing connection")(page)
    page.get_by_label(re.compile(r"^Billing provider")).select_option("anthropic")
    check_option("radio", "MOSAIC fetches them")(page)
    for label, text in (
        ("Connection name", "Claude, production workspace"),
        ("Anthropic organization ID", "00000000-1111-2222-3333-444444444444"),
        ("Workspace ID", "wrkspc_01FictionalDemo"),
        ("Billing rule ID", "fdrl_01FictionalBilling"),
        ("Microsoft Entra application ID URI", "api://fictional-anthropic"),
    ):
        fill_labelled(f"^{label}", text)(page)
    page.get_by_text("How to set this up in the Claude Console", exact=True).click()
    page.get_by_role("button", name="Copy object ID", exact=True).wait_for()
    check_option("checkbox", "Fetch last month\u2019s figures every month")(page)


def edit_anthropic_billing(page: Page) -> None:
    """Open the fictional saved connection, and save nothing."""

    sources = page.get_by_role("table", name="Connected billing sources", exact=True)
    row = sources.get_by_role("row").filter(has_text="Anthropic (Claude API)")
    row.get_by_role("button", name="Edit", exact=True).click()
    page.get_by_role("button", name="Save connection", exact=True).wait_for()


def open_contact_center(path: str) -> Action:
    """Add the fictional contact's second center, then open a page about it.

    ``{center}`` and ``{change}`` in the path are its ID and its waiting change request's.
    """

    def act(page: Page) -> None:
        api = page.evaluate("window.__MOSAIC_CONFIG__.apiBaseUrl")
        if not isinstance(api, str) or not re.fullmatch(r"http://127\.0\.0\.1:\d+", api):
            raise CaptureError("Contact captures require the local fictional API.")
        added = page.request.post(f"{api}/_demo/contact-center")
        if not added.ok:
            raise CaptureError("The fictional contact's cost center was not available.")
        ids = added.json()
        target = path.format(center=ids["centerId"], change=ids["changeRequestId"])
        page.goto(page.evaluate("window.location.origin") + target)
        _settle(page)

    return act


def open_new_models(path: str) -> Action:
    """Add the fictional rules and the new models they hold, then open a page about them.

    ``{center}`` in the path is the ID of a cost center that has rules.
    """

    def act(page: Page) -> None:
        api = page.evaluate("window.__MOSAIC_CONFIG__.apiBaseUrl")
        if not isinstance(api, str) or not re.fullmatch(r"http://127\.0\.0\.1:\d+", api):
            raise CaptureError("New model captures require the local fictional API.")
        added = page.request.post(f"{api}/_demo/new-model-rules", timeout=120_000)
        if not added.ok:
            raise CaptureError("The fictional rules for new models were not available.")
        target = path.format(center=added.json()["centerId"])
        page.goto(page.evaluate("window.location.origin") + target)
        _settle(page)

    return act


def draft_change_request(page: Page) -> None:
    """Fill the change form. Nothing is sent."""

    page.get_by_role("spinbutton", name="New shared budget").fill("200")
    page.get_by_role("textbox", name="Why").fill(
        "The research pilot runs into next month, and the forecast passes the "
        "budget before this month ends."
    )


def _review_fictional_edge(page: Page) -> None:
    _fictional_edge(page)
    click_button("Publish a model")(page)
    page.get_by_role("combobox", name="Gateway", exact=True).select_option(label="Field Lab APIM")
    page.get_by_role("combobox", name="Gateway runtime", exact=True).select_option(
        label="plant-edge (self-hosted)"
    )
    commercial = page.get_by_role("row").filter(has_text="contoso-azure-")
    commercial.get_by_role("checkbox", name="Publish gpt-4o-mini", exact=True).check()
    click_button(re.compile(r"^Configure$"))(page)
    click_button("Review plan")(page)
    _assert_fictional_local_review(page)


def _review_fictional_edge_mcp(page: Page) -> None:
    _fictional_edge(page)
    click_button("Publish an MCP server")(page)
    page.get_by_role("combobox", name="Gateway", exact=True).select_option(label="Field Lab APIM")
    page.get_by_role("combobox", name="Gateway runtime", exact=True).select_option(
        label="plant-edge (self-hosted)"
    )
    page.get_by_role("checkbox", name="Publish IT Service Desk", exact=True).check()
    click_button(re.compile(r"^Configure$"))(page)
    click_button("Review plan")(page)
    _assert_fictional_local_review(page)
    if not page.get_by_text("Attach shared OAuth discovery", exact=True).is_visible():
        raise CaptureError("The MCP review must show both APIM attachments.")


PRIVATE_SERVER = "vllm.models.contoso.com:8443"
PRIVATE_SECRET = "https://kv-contoso-ai.vault.azure.net/secrets/demo-vllm-key"
PRIVATE_MODEL = "fictional/Plant-Chat"


def _register_private_server(page: Page) -> None:
    """Fill the Self-hosted tab for the fictional edge gateway. Never submitted."""

    _fictional_edge(page)
    click_tab("Self-hosted")(page)
    gateway = page.get_by_role("combobox", name="Self-hosted gateway")
    choice = gateway.locator("option", has_text="plant-edge")
    choice.wait_for(state="attached")
    # The label of a required field ends in an asterisk, so select_option can't find it by name.
    gateway.select_option(value=choice.get_attribute("value"))
    fill_textbox("Server address", f"https://{PRIVATE_SERVER}")(page)
    page.get_by_role("checkbox", name=re.compile(r"^I approve plant-edge to call")).check()
    fill_textbox("Key Vault secret URI", PRIVATE_SECRET)(page)
    fill_text("Model 1 ID", PRIVATE_MODEL)(page)


def _review_private_server(page: Page) -> None:
    """Register the fictional vLLM server through MOSAIC's API, then review a draft for it."""

    _fictional_edge(page)
    api = page.evaluate("window.__MOSAIC_CONFIG__.apiBaseUrl")
    parent_id = page.request.post(f"{api}/_demo/self-hosted-parent").json()["id"]
    runtime = page.request.get(f"{api}/api/v1/gateways/{parent_id}/self-hosted").json()[0]
    registered = page.request.post(f"{api}/api/v1/model-endpoints", data={
        "name": "Plant vLLM",
        "provider": "openAiCompatible",
        "compatibleChat": True,
        "endpoint": f"https://{PRIVATE_SERVER}",
        "environment": "production",
        "credentialSecretUri": PRIVATE_SECRET,
        "deployments": [{
            "deploymentName": PRIVATE_MODEL, "modelName": PRIVATE_MODEL, "apiShape": "openAiChat",
        }],
        "selfHosted": {
            "runtimeId": runtime["id"], "server": "vllm", "protection": "apiKey",
            "approvedAddress": PRIVATE_SERVER,
        },
    })
    if not registered.ok:
        raise CaptureError(f"The fictional model server was refused: {registered.text()[:300]}")
    page.reload()
    _settle(page)
    click_button("Publish a model")(page)
    page.get_by_role("combobox", name="Gateway", exact=True).select_option(label="Field Lab APIM")
    page.get_by_role("checkbox", name=f"Publish {PRIVATE_MODEL}", exact=True).check()
    click_button(re.compile(r"^Configure$"))(page)
    click_button("Save publication draft")(page)
    click_button("Review publication")(page)
    review = page.get_by_role("region", name="Offline publication review", exact=True)
    review.get_by_text("Approved address", exact=True).wait_for()
    review.get_by_text(PRIVATE_SERVER, exact=True).wait_for()
    page.evaluate("window.scrollTo(0, 0)")


def self_hosted_stage(stage: str) -> Action:
    """Walk the fictional runtime to a stage through MOSAIC's own services, then reload."""

    def act(page: Page) -> None:
        _fictional_edge(page)
        api = page.evaluate("window.__MOSAIC_CONFIG__.apiBaseUrl")
        if not page.request.post(f"{api}/_demo/self-hosted-stage/{stage}").ok:
            raise CaptureError(f"The fictional runtime could not reach the {stage} stage.")
        page.reload()
        _settle(page)

    return act


def self_hosted_usage(step: str) -> Action:
    """Have the fictional runtime report its invented calls, or have MOSAIC count them too."""

    def act(page: Page) -> None:
        _fictional_edge(page)
        api = page.evaluate("window.__MOSAIC_CONFIG__.apiBaseUrl")
        if not page.request.post(f"{api}/_demo/self-hosted-usage/{step}", timeout=180_000).ok:
            raise CaptureError(f"The fictional runtime's calls could not be {step}.")
        page.reload()
        _settle(page)

    return act


def retire_edge(page: Page) -> None:
    """Open the page that retires the fictional runtime, and fill in that it no longer exists."""

    select_option("Parent APIM service", "Field Lab APIM")(page)
    click_button(re.compile(r"plant-edge"))(page)
    click_button("Retire this gateway")(page)
    page.get_by_role("radio", name="No, it no longer exists", exact=True).check()
    page.get_by_role("combobox", name="What happened to it?").select_option(
        label="Its cluster was deleted"
    )
    fill_textbox("Type plant-edge to confirm", "plant-edge")(page)
    for name in (
        "No copy of plant-edge is running", "The Azure portal shows no connected instance of it",
    ):
        page.get_by_role("checkbox", name=name, exact=True).check()
    page.evaluate("window.scrollTo(0, 0)")


def _review_self_hosted_stage(stage: str, verdict: str) -> Action:
    def act(page: Page) -> None:
        self_hosted_stage(stage)(page)
        page.locator('[data-publication-gateway="Field Lab APIM"]').first.click()
        click_button("Review changes")(page)
        _visible_text(page, verdict).wait_for()
        page.evaluate("window.scrollTo(0, 0)")

    return act


def _assert_fictional_local_review(page: Page) -> None:
    page.get_by_role("heading", name="Gateway\u2013API association", exact=True).wait_for()
    page.evaluate("window.scrollTo(0, 0)")
    for locator in (
        # Nothing has been measured, so the plan may only attach the API closed.
        page.get_by_text("Apply attaches this API closed", exact=True),
        page.get_by_role("heading", name="Gateway\u2013API association", exact=True),
        page.get_by_role("heading", name=re.compile(r"^Caller connection\b")),
        page.get_by_text("No fallback to Azure ingress.", exact=False),
    ):
        box = locator.bounding_box()
        viewport = page.viewport_size
        if not box or not viewport or box["y"] < 0 or box["y"] + box["height"] > viewport["height"]:
            raise CaptureError(f"The publication review is clipped: {locator}: {box}, {viewport}.")


def select_first_resource(list_name: str) -> Action:
    def act(page: Page) -> None:
        page.get_by_role("list", name=list_name, exact=True).get_by_role("button").first.click()

    return act


def select_resource_request(page: Page) -> None:
    page.get_by_role("list", name="Requests", exact=True).get_by_role("button").filter(
        has=page.get_by_text("Jordan Rowan", exact=True)
    ).first.click()

def select_form_request(page: Page) -> None:
    page.get_by_role("list", name="Requests", exact=True).get_by_role("button").filter(
        has=page.get_by_text("Resource access", exact=True)
    ).filter(
        has=page.get_by_text("Megan Bowen", exact=True)
    ).first.click()


def review_form_request(page: Page) -> None:
    select_form_request(page)
    click_button("Approve")(page)
    _visible_text(page, "Recorded form v3").wait_for()


def open_answer_policy(page: Page) -> None:
    click_button(re.compile("^Synthetic data in production"))(page)
    click_button("Edit policy")(page)
    _visible_text(page, "Data class: Public / synthetic").wait_for()
    page.get_by_text(re.compile(r"^Would approve \d+ of the")).first.wait_for()


def review_form_requests(page: Page) -> None:
    click_button("Bulk resource approval review")(page)
    _settle(page)
    for name in ("Megan Bowen", "Patti Fernandez"):
        page.get_by_role("checkbox", name=re.compile(rf"^{re.escape(name)}\s")).check()
    click_button("Review 2 requests")(page)
    _visible_text(page, "Review recorded evidence").wait_for()


def fill_governance_questions(page: Page) -> None:
    click_button("View access options for gpt-4o-mini")(page)
    select_access_offering("Azure Commercial")(page)
    select_option("Cost center for GPT-4o mini", "General")(page)
    click_button("Continue request")(page)
    click_button("Next: Questions")(page)
    fill_textbox(
        "Intended usage", "Summarize synthetic research notes in a demonstration assistant."
    )(page)
    select_option("Data class", "Other")(page)
    fill_textbox("Custom answer for Data class", "Fictional research notes")(page)
    uses = page.get_by_role("group", name="Use cases (required)")
    uses.get_by_role("checkbox", name="Summarization").check()
    uses.get_by_role("checkbox", name="Classification").check()
    uses.get_by_role("checkbox", name="Other (write in)").check()
    fill_textbox("Custom answer for Use cases", "Compare drafts with fictional analyst notes.")(page)
    fill_textbox("Charge reference", "DEMO-167")(page)
    page.get_by_role("checkbox", name=re.compile("I acknowledge this statement")).check()
    fill_textbox("Justification (optional)", "Pilot for a fictional research team.")(page)


def draft_governance_request(page: Page) -> None:
    fill_governance_questions(page)
    click_button("Next: Review")(page)
    _visible_text(page, "Review your answers").wait_for()


def click_detail_menu_action(name: str) -> Action:
    def act(page: Page) -> None:
        page.get_by_role("button", name=re.compile(r"^More actions")).filter(
            visible=True
        ).first.click()
        page.get_by_role("menuitem", name=name, exact=True).click()

    return act


def click_link(name: str) -> Action:
    def act(page: Page) -> None:
        page.get_by_role("link", name=name, exact=True).filter(visible=True).first.click()

    return act


def select_option(label: str, starts_with: str) -> Action:
    """Choose the first option of the labelled select whose text starts with ``starts_with``."""

    def act(page: Page) -> None:
        select = page.get_by_label(label, exact=True)
        texts: list[str] = select.locator("option").all_inner_texts()
        choice = next(text for text in texts if text.strip().startswith(starts_with))
        select.select_option(label=choice.strip())

    return act


def fill_text(label: str, text: str) -> Action:
    def act(page: Page) -> None:
        page.get_by_label(label, exact=True).filter(visible=True).first.fill(text)

    return act


def fill_textbox(name: str, text: str) -> Action:
    """Fill the text box with this accessible name, which leaves out a required field's marker."""

    def act(page: Page) -> None:
        page.get_by_role("textbox", name=name, exact=True).filter(visible=True).first.fill(text)

    return act


def check_option(role: str, name: str) -> Action:
    """Choose the radio button, or tick the checkbox, with this accessible name."""

    def act(page: Page) -> None:
        page.get_by_role(role, name=name, exact=True).filter(visible=True).first.check()

    return act


def register_for_government_gateways(page: Page) -> None:
    """Fill the AWS Bedrock tab for the fictional Government gateway, and never submit it."""

    page.get_by_role("radio", name=re.compile(r"^Azure Government gateways")).check()
    page.get_by_role("combobox", name=re.compile(r"^Azure Government connection")).select_option(
        label="Government management"
    )
    fill_textbox("Endpoint URL", "https://bedrock-mantle.us-gov-west-1.api.aws")(page)
    fill_textbox(
        "Key Vault secret URI",
        "https://kv-contoso-gov.vault.usgovcloudapi.net/secrets/demo-bedrock-key",
    )(page)
    fill_text("Model 1 ID", "anthropic.claude-sonnet-5-5")(page)


def register_anthropic_for_government_gateways(page: Page) -> None:
    """Fill the Anthropic API tab for the fictional Government gateway, and never submit it."""

    page.get_by_role("radio", name=re.compile(r"^Azure Government gateways")).check()
    page.get_by_role("combobox", name=re.compile(r"^Azure Government connection")).select_option(
        label="Government management"
    )
    fill_textbox(
        "Key Vault secret URI",
        "https://kv-contoso-gov.vault.usgovcloudapi.net/secrets/demo-anthropic-key",
    )(page)
    fill_text("Model 1 ID", "claude-sonnet-5-6")(page)
    fill_textbox("Display name", "Claude for Government")(page)


def open_custom_colors(page: Page) -> None:
    """Open the portal's own-colors dialog from the account menu. Nothing in it reaches the API."""

    page.get_by_role("button", name=re.compile("^Account menu for ")).filter(visible=True).click()
    page.get_by_role("menuitem", name="Custom colors", exact=True).click()
    page.get_by_role("dialog", name="Your custom colors").wait_for()


def fill_labelled(pattern: str, text: str) -> Action:
    """Fill the field whose label matches, such as a password field, which has no textbox role."""

    def act(page: Page) -> None:
        page.get_by_label(re.compile(pattern)).filter(visible=True).first.fill(text)

    return act


def open_grant_connection(model: str, cost_center: str, *, cloud: str | None = None) -> Action:
    def act(page: Page) -> None:
        page.get_by_role("button", name=f"View access for {model}", exact=True).click()
        _settle(page)
        dialog = page.get_by_role("dialog")
        select = dialog.get_by_role("combobox", name="Grant", exact=True)
        if select.count():
            choices = [
                text.strip()
                for text in select.locator("option").all_inner_texts()
                if grant_option_matches(text.strip(), cost_center, cloud)
            ]
            if len(choices) != 1:
                raise CaptureError(f"Expected one ready direct {model} grant in {cost_center}")
            select.select_option(label=choices[0])
        dialog.get_by_text(re.compile(rf"^{re.escape(cost_center)} ·")).filter(
            visible=True
        ).first.wait_for()
        dialog.get_by_role("button", name="Connection details", exact=True).click()

    return act


def open_automatic_access(model: str, cost_center: str, *, connection: bool = False) -> Action:
    def act(page: Page) -> None:
        page.get_by_role("button", name=f"View access for {model}", exact=True).click()
        _settle(page)
        dialog = page.get_by_role("dialog")
        select = dialog.get_by_role("combobox", name="Grant", exact=True)
        if select.count():
            choices = [
                text.strip()
                for text in select.locator("option").all_inner_texts()
                if text.strip().startswith(cost_center + " ·")
            ]
            if len(choices) != 1:
                raise CaptureError(f"Expected one automatic {model} grant in {cost_center}")
            select.select_option(label=choices[0])
        dialog.get_by_text("Automatic through your cost center", exact=True).filter(
            visible=True
        ).first.wait_for()
        if connection:
            dialog.get_by_role("button", name="Connection details", exact=True).click()

    return act


def explain_cost_center_header(page: Page) -> None:
    page.get_by_role("button", name="About the cost center header", exact=True).click()
    info = page.get_by_role("dialog", name="About the cost center header", exact=True)
    info.get_by_text(re.compile(r"^Why: ")).wait_for()
    info.get_by_text("How the cost center is chosen", exact=True).click()


def check_who_pays(caller: str, resource: str) -> Action:
    def act(page: Page) -> None:
        card = page.get_by_role("region", name="Who pays?", exact=True)
        card.get_by_role("combobox", name="Caller", exact=True).select_option(label=caller)
        card.get_by_role("combobox", name="Resource", exact=True).select_option(label=resource)
        card.get_by_role("button", name="Check", exact=True).click()
        card.get_by_text(re.compile(r"^Without the header: ")).wait_for()

    return act


def select_access_offering(cloud: str) -> Action:
    def act(page: Page) -> None:
        select = page.get_by_role("dialog").get_by_role(
            "combobox", name="Access option", exact=True
        )
        choices = [
            text.strip() for text in select.locator("option").all_inner_texts() if cloud in text
        ]
        if len(choices) != 1:
            raise CaptureError(f"Expected one {cloud} access offering")
        select.select_option(label=choices[0])

    return act


def wait_for_text(text: str) -> Action:
    def act(page: Page) -> None:
        _visible_text(page, text).wait_for(timeout=30_000)

    return act


def open_disclosure(summary: str) -> Action:
    def act(page: Page) -> None:
        page.locator("summary").filter(has_text=summary).filter(visible=True).first.click()

    return act


def choose_import_gateway(name: str) -> Action:
    def act(page: Page) -> None:
        gateways = page.get_by_role("combobox", name="Gateway to import from", exact=True)
        option = gateways.locator("option").filter(has_text=name)
        gateways.select_option(value=option.first.get_attribute("value"))

    return act


def check_box(name: str) -> Action:
    def act(page: Page) -> None:
        page.get_by_role("checkbox", name=name, exact=True).check()

    return act


def wait_for_list(name: str) -> Action:
    def act(page: Page) -> None:
        page.get_by_role("list", name=name, exact=True).wait_for()

    return act


def choose_fallback_chain(page: Page) -> None:
    """Choose the fallback pool type on the pool editor's Routing step."""

    page.get_by_role("radio", name=re.compile(r"^Fallback chain")).check()


def preview_cost_center_creation(page: Page) -> None:
    fill_textbox("Name", "Responsible AI evaluation")(page)
    fill_textbox("Code", "RAI-620")(page)
    page.get_by_role("radio", name="Create with MOSAIC", exact=True).check()
    fill_textbox("New group display name", "Contoso RAI-620 access")(page)
    wait_for_text("Creation preview")(page)
    page.get_by_text("Directory capabilities and optional permissions", exact=True).click()


def review_cost_center_request(page: Page) -> None:
    click_button("Responsible AI evaluation")(page)
    page.wait_for_function(
        "new URLSearchParams(location.search).get('requestKind') === 'costCenter'"
    )
    page.goto(page.url + "&mode=review")
    page.get_by_role("heading", name="Review cost-center request", exact=True).wait_for()


def review_cost_center_membership(page: Page) -> None:
    click_button("Customer Support")(page)
    page.wait_for_function(
        "new URLSearchParams(location.search).get('requestKind') === 'costCenterMembership'"
    )
    page.goto(page.url + "&mode=review")
    page.get_by_role("heading", name="Review membership request", exact=True).wait_for()


def review_demo_changes(page: Page) -> None:
    select_option("Published model", "GPT-4o")(page)
    page.get_by_role("switch", name="Dedicated subscription keys", exact=True).uncheck()
    click_button("Save access settings")(page)
    page.get_by_role("button", name="Review model changes", exact=True).click()
    _visible_text(page, "Your changes").wait_for(state="visible")


def review_demo_requests(page: Page) -> None:
    click_button("Bulk resource approval review")(page)
    _settle(page)
    # Show the unknown requester and the registered requester with a changed sign-in name.
    for name in ("Jordan Rowan", "Pradeep Gupta"):
        page.get_by_role("checkbox", name=re.compile(rf"^{re.escape(name)}\s")).check()
    click_button("Review 2 requests")(page)


def scroll_to_text(text: str, margin: int = 24) -> Action:
    """Scroll the window or open drawer so the text sits below its header."""

    def act(page: Page) -> None:
        box = _visible_text(page, text).bounding_box()
        if box is None:
            raise CaptureError(f"{text!r} has no layout box to scroll to")
        target = _visible_text(page, text)
        target.evaluate(
            """(element, margin) => {
              const drawer = element.closest('.resource-drawer-body')
              if (drawer) {
                drawer.scrollBy(0, element.getBoundingClientRect().top
                  - drawer.getBoundingClientRect().top - margin)
              } else {
                window.scrollBy(0, element.getBoundingClientRect().top - margin)
              }
            }""",
            margin,
        )

    return act


# The README embeds these by name. Keep the two in step: a renamed or removed shot here needs its
# README reference updated, and a new README screenshot needs an entry here.
OPEN_GATEWAY = (click_button("Contoso AI Gateway"), wait_for_text("Read-only"))
# The overview's usage panels, gateway health, and pools load after its inventory counts.
DASHBOARD_LOADED = (
    wait_for_text("Contoso Support Copilot"),
    wait_for_text("Partner Gateway"),
    wait_for_text("published pool"),
)
TELEMETRY_READY = "This gateway is ready for usage analytics."


def select_deployment_account(page: Page) -> Locator:
    if page.viewport_size and page.viewport_size["width"] <= 640:
        page.get_by_role("button", name="Back to list", exact=True).click()
    accounts = page.get_by_role("list", name="Registered model endpoints", exact=True)
    accounts.get_by_role("button", name=re.compile(r"^Contoso Azure OpenAI\b")).click()
    detail = page.get_by_role("region", name="Model endpoint details", exact=True)
    detail.get_by_role("heading", name="Contoso Azure OpenAI", exact=True).wait_for()
    return detail


def configure_model_deployment(page: Page) -> None:
    """Reach deployment configuration using only the locally seeded fictional Azure account."""
    detail = select_deployment_account(page)
    detail.get_by_role("button", name="Deploy model", exact=True).click()
    page.get_by_text("Model configuration", exact=True).wait_for()
    opt_in = page.get_by_role("checkbox", name=re.compile(r"^Allow MOSAIC"))
    if opt_in.count():
        opt_in.check()
        page.get_by_role("button", name="Enable Manage deployments", exact=True).click()
        page.get_by_role("button", name="Return to read-only", exact=True).wait_for()
    page.get_by_label("Search available models", exact=True).fill("gpt-4.1")
    select_option("Model and exact version", "gpt-4.1")(page)
    select_option("Deployment type", "GlobalStandard")(page)
    page.get_by_label("New deployment name", exact=False).fill("contoso-gpt-41-eval")
    page.get_by_text(re.compile(r"Subscription quota: 2000 available")).wait_for()


def show_deployment_readiness(page: Page) -> None:
    """Illustrate missing permissions without changing the seeded account or any Azure roles."""

    def blocked_access(route: Route) -> None:
        response = route.fetch()
        payload = response.json()
        payload.update(
            canDeploy=False,
            evaluation="denied",
            missingActions=["Microsoft.CognitiveServices/accounts/deployments/write"],
            quotaStatus="empty",
        )
        route.fulfill(response=response, json=payload)

    page.route("**/api/v1/model-endpoints/*/deployment-access", blocked_access)
    detail = select_deployment_account(page)
    readiness = detail.get_by_role("region", name="Deployment readiness", exact=True)
    readiness.get_by_text("Cognitive Services Usages Reader", exact=True).wait_for()
    readiness.get_by_text("Not verified", exact=True).last.wait_for()
    viewport = page.viewport_size
    assert viewport is not None
    try:
        page.set_viewport_size({"width": 390, "height": viewport["height"]})
        _assert_no_document_overflow(page, "deployment readiness at 390px", expected_width=390)
    finally:
        page.set_viewport_size(viewport)
    readiness.scroll_into_view_if_needed()


def preview_gateway_limit_refusal(page: Page) -> None:
    page.get_by_role("button", name="New grant", exact=True).click()
    page.get_by_role("heading", name="New grant", exact=True).wait_for()
    page.get_by_role("combobox", name=re.compile(r"^Subject(?:\s|$)")).select_option(index=1)
    resources = page.get_by_role("combobox", name=re.compile(r"^Resource(?:\s|$)"))
    target = resources.locator("option").filter(
        has_text="Historical text embeddings (unverified)"
    )
    if target.count() != 1:
        raise CaptureError("The fictional historical embeddings option must be unique")
    resources.select_option(value=target.get_attribute("value"))
    centers = page.get_by_label("Cost center", exact=True)
    general = centers.locator("option").filter(has_text=re.compile(r"^General \("))
    if general.count() != 1:
        raise CaptureError("The fictional General cost center must be unique")
    centers.select_option(value=general.get_attribute("value"))
    page.get_by_role("radio", name="Set explicit grant limits", exact=True).check()
    page.get_by_label("Tokens per minute", exact=True).fill("1000")
    page.get_by_role("button", name="Grant access", exact=True).click()
    page.get_by_text("Unable to save grant", exact=True).wait_for()
    page.get_by_text(
        "This resource does not use a documented LLM token API schema.", exact=True
    ).first.wait_for()


def verify_guided_workspace(page: Page) -> None:
    if page.get_by_role("navigation", name="Guided release").count() != 1:
        raise CaptureError("The fictional provider workspace did not use Guided release")
    if page.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
        raise CaptureError("The provider workspace overflows the document")


def review_bedrock_release(page: Page) -> None:
    _review_declared_release(page, "bedrock")


def review_vertex_release(page: Page) -> None:
    _review_declared_release(page, "vertex")


def review_compatible_release(page: Page) -> None:
    _review_declared_release(page, "compatible")


def _review_declared_release(
    page: Page, release: Literal["bedrock", "vertex", "compatible"]
) -> None:
    """Create only fictional saved intent through the normal API; never apply the review."""

    api_base = page.evaluate("window.__MOSAIC_CONFIG__.apiBaseUrl")
    if not isinstance(api_base, str) or not re.fullmatch(r"http://127\.0\.0\.1:\d+", api_base):
        raise CaptureError("The provider fixture requires the injected loopback demo API")

    def get(path: str) -> list[dict[str, object]]:
        response = page.request.get(api_base + path)
        if not response.ok:
            raise CaptureError(f"Fictional provider fixture read failed: {response.status}")
        return response.json()

    def post(path: str, payload: dict[str, object]) -> dict[str, object]:
        response = page.request.post(api_base + path, data=payload)
        if not response.ok:
            raise CaptureError(f"Fictional provider fixture save failed: {response.status}")
        return response.json()

    endpoints = get("/api/v1/model-endpoints")
    vertex = release == "vertex"
    endpoint_name, publication_name, model_id = {
        "bedrock": (
            "Fictional Bedrock East", "Fictional Claude release", "anthropic.claude-sonnet-5",
        ),
        "vertex": ("Fictional Vertex US", "Fictional Gemini review", "gemini-3.8-flash"),
        "compatible": (
            "Fictional compatible provider", "Fictional chat release", "fictional/Exact-Model",
        ),
    }[release]
    endpoint = next((item for item in endpoints if item["name"] == endpoint_name), None)
    if endpoint is None:
        registration: dict[str, object] = {
            "endpoint": "https://bedrock-mantle.us-east-1.api.aws",
            "credentialSecretUri": "https://kv-contoso-ai.vault.azure.net/secrets/demo-bedrock-key",
            "name": "Fictional Bedrock East", "environment": "production",
            "deployments": [{
                "deploymentName": "anthropic.claude-sonnet-5", "modelName": "claude-sonnet-5",
                "apiShape": "anthropicMessages",
            }],
        }
        if vertex:
            registration = {
                "provider": "googleVertex",
                "endpoint": "https://aiplatform.us.rep.googleapis.com",
                "name": endpoint_name, "environment": "production",
                "vertex": {
                    "projectId": "fictional-vertex-project", "location": "us",
                    "apiVersion": "v1", "authMode": "workloadIdentityFederation",
                    "serviceAccount": "fictional@fictional-vertex-project.iam.gserviceaccount.com",
                    "workloadIdentityAudience": "//iam.googleapis.com/projects/000000000000/"
                    "locations/global/workloadIdentityPools/fictional/providers/fictional",
                    "entraAudience": "api://00000000-1111-2222-3333-444444444444",
                },
                "deployments": [{
                    "deploymentName": model_id, "modelName": model_id, "apiShape": "vertexGemini",
                }],
            }
        elif release == "compatible":
            registration = {
                "provider": "openAiCompatible", "compatibleChat": True,
                "endpoint": "https://models.contoso.com/openai/v1",
                "credentialSecretUri":
                    "https://kv-contoso-ai.vault.azure.net/secrets/demo-custom-key",
                "name": endpoint_name, "environment": "production",
                "deployments": [{
                    "deploymentName": model_id, "modelName": model_id, "apiShape": "openAiChat",
                }],
            }
        endpoint = post("/api/v1/model-endpoints", registration)
    publications = get("/api/v1/publications")
    if not any(item["displayName"] == publication_name for item in publications):
        gateways = get("/api/v1/gateways")
        gateway = next(item for item in gateways if item["name"] == "Contoso AI Gateway")
        post("/api/v1/publications", {
            "gatewayId": gateway["id"], "modelEndpointId": endpoint["id"],
            "deploymentName": model_id,
            "displayName": publication_name,
            "governedAccess": {"keysEnabled": True, "entraEnabled": True},
            "enforcement": None if vertex else {
                "counterKeyExpression": "@(context.Subscription.Id)",
                "tokensPerMinute": 12000, "estimatePromptTokens": True,
            },
        })
    page.reload()
    # The page opens the first published model. On a phone, its details hide the list.
    if page.viewport_size and page.viewport_size["width"] <= 640:
        page.get_by_role("button", name="Back to list", exact=True).click()
    click_button(publication_name)(page)
    selected = page.get_by_role("region", name="Published model details", exact=True).filter(
        has=page.get_by_role("heading", name=publication_name, exact=True)
    )
    selected.get_by_role("button", name="Review publish plan", exact=True).click()
    title = "Offline review" if vertex else "Review model access"
    page.get_by_role("heading", name=title, exact=True).wait_for()
    apply = page.get_by_role("button", name="Apply reviewed plan", exact=True)
    apply.wait_for()
    if vertex and apply.is_enabled():
        raise CaptureError("Unproved Vertex execution must remain blocked")
    verify_guided_workspace(page)


# Fictional. The console masks it, and the demo has nothing that could send it to Anthropic.
ANTHROPIC_DEMO_KEY = "demo-anthropic-key-not-a-real-key-0000"
OPENAI_DEMO_KEY = "demo-openai-key-not-a-real-key-0000"
BEDROCK_DEMO_KEY = "demo-bedrock-key-not-a-real-key-0000"

# Filled in and never submitted.
REGISTER_OPENAI: tuple[Action, ...] = (
    click_tab("OpenAI API"),
    select_option("OpenAI region", "Europe"),
    fill_labelled(r"^OpenAI project key", OPENAI_DEMO_KEY),
    fill_text("Model 1 ID", "gpt-4.1"),
    click_button("Add a model"),
    fill_text("Model 2 ID", "gpt-4.1-mini"),
    fill_textbox("Display name", "Support assistant"),
)


def open_anthropic_list(page: Page) -> None:
    """Open the fictional Claude endpoint's Model discovery page, where reading is still off."""

    open_anthropic_endpoint(page)
    click_button("Model discovery")(page)
    wait_for_text("Discover model changes")(page)


def confirm_model_list(page: Page) -> None:
    """Ask to turn reading on, and stop at what it says."""

    open_anthropic_list(page)
    page.get_by_role("switch", name=re.compile(r"^Let MOSAIC read Anthropic")).click()
    page.get_by_role("dialog").get_by_role("button", name="Turn on").wait_for()


def read_model_list(page: Page) -> None:
    """Turn reading on and read the invented list twice, so something has changed."""

    open_anthropic_list(page)
    switch = page.get_by_role("switch", name=re.compile(r"^Let MOSAIC read Anthropic"))
    if not switch.is_checked():
        switch.click()
        page.get_by_role("dialog").get_by_role("button", name="Turn on").click()
    discover = page.get_by_role("button", name="Discover changes", exact=True)
    discover.click()
    wait_for_text("First read")(page)
    discover.click()
    wait_for_text("Retirement date added")(page)


def open_aws_list(page: Page) -> None:
    """Open the fictional Bedrock endpoint's Model discovery page, where a role renews its key."""

    open_bedrock_key(page)
    click_button("Model discovery")(page)
    wait_for_text("Discover model changes")(page)


def confirm_aws_list(page: Page) -> None:
    """Ask to turn on reading AWS's list, and stop at what it says."""

    open_aws_list(page)
    page.get_by_role("switch", name=re.compile(r"^Let MOSAIC read AWS")).click()
    page.get_by_role("dialog").get_by_role("button", name="Turn on").wait_for()


def read_aws_list(page: Page) -> None:
    """Read the invented AWS list twice, and open the declared model to show its profiles."""

    open_aws_list(page)
    switch = page.get_by_role("switch", name=re.compile(r"^Let MOSAIC read AWS"))
    switch.wait_for()
    if not switch.is_checked():
        switch.click()
        page.get_by_role("dialog").get_by_role("button", name="Turn on").click()
    discover = page.get_by_role("button", name="Discover changes", exact=True)
    discover.click()
    wait_for_text("First read")(page)
    discover.click()
    wait_for_text("End date added")(page)
    page.get_by_role("button", name=re.compile(r"^Claude Sonnet 5")).click()
    wait_for_text("Inference profiles for this model")(page)


def open_anthropic_endpoint(page: Page) -> None:
    """Register a fictional Anthropic endpoint through the normal API. Never choose Check key."""

    api = page.evaluate("window.__MOSAIC_CONFIG__.apiBaseUrl")
    if not isinstance(api, str) or not re.fullmatch(r"http://127\.0\.0\.1:\d+", api):
        raise CaptureError("The Anthropic fixture requires the injected loopback demo API")
    name = "Claude research"
    endpoints = page.request.get(f"{api}/api/v1/model-endpoints")
    if not endpoints.ok:
        raise CaptureError(f"Fictional Anthropic fixture read failed: {endpoints.status}")
    if not any(item["name"] == name for item in endpoints.json()):
        saved = page.request.post(f"{api}/api/v1/model-endpoints", data={
            "provider": "anthropic", "apiKey": ANTHROPIC_DEMO_KEY,
            "name": name, "environment": "production",
            "anthropic": {"usProcessingOnly": True},
            "deployments": [
                {"deploymentName": model, "modelName": model, "apiShape": "anthropicMessages"}
                for model in ("claude-opus-5-6", "claude-sonnet-5-6")
            ],
        })
        if not saved.ok:
            raise CaptureError(f"Fictional Anthropic fixture save failed: {saved.status}")
    page.reload()
    click_button(name)(page)
    wait_for_text("Key not checked yet")(page)



def open_bedrock_key(page: Page) -> None:
    """Register a fictional Bedrock endpoint and turn renewal on, against the demo's own AWS."""

    api = page.evaluate("window.__MOSAIC_CONFIG__.apiBaseUrl")
    if not isinstance(api, str) or not re.fullmatch(r"http://127\.0\.0\.1:\d+", api):
        raise CaptureError("The Bedrock key fixture requires the injected loopback demo API")
    name = "Fictional Bedrock West"
    endpoints = page.request.get(f"{api}/api/v1/model-endpoints")
    if not endpoints.ok:
        raise CaptureError(f"Fictional Bedrock fixture read failed: {endpoints.status}")
    if not any(item["name"] == name for item in endpoints.json()):
        saved = page.request.post(f"{api}/api/v1/model-endpoints", data={
            "provider": "awsBedrock", "apiKey": BEDROCK_DEMO_KEY,
            "endpoint": "https://bedrock-mantle.us-west-2.api.aws",
            "name": name, "environment": "production",
            "deployments": [{
                "deploymentName": "anthropic.claude-sonnet-5", "modelName": "claude-sonnet-5",
                "apiShape": "anthropicMessages",
            }],
        })
        if not saved.ok:
            raise CaptureError(f"Fictional Bedrock fixture save failed: {saved.status}")
        renewed = page.request.put(
            f"{api}/api/v1/bedrock-keys/{saved.json()['id']}/renewal",
            data={"roleArn": "arn:aws:iam::111122223333:role/fictional-bedrock-keys"},
        )
        if not renewed.ok:
            raise CaptureError(f"Fictional Bedrock renewal failed: {renewed.status}")
    page.reload()
    click_button(name)(page)
    wait_for_text("Renew automatically")(page)
    click_button(re.compile(r"^How MOSAIC knows"))(page)
    wait_for_text("AWS accepted the key")(page)
    scroll_to_text("Renew automatically", margin=140)(page)


SHOTS: list[Shot] = [
    # The same view in both themes, shown side by side.
    Shot(
        "console-dashboard-light",
        "console",
        "/dashboard",
        "light",
        "MOSAIC groups",
        actions=DASHBOARD_LOADED,
        height=2450,
    ),
    Shot(
        "console-dashboard-dark",
        "console",
        "/dashboard",
        "dark",
        "MOSAIC groups",
        actions=DASHBOARD_LOADED,
        height=2450,
    ),
    Shot("portal-catalog-light", "portal", "/catalog", "light", "Docs search MCP", height=1040),
    Shot("portal-catalog-dark", "portal", "/catalog", "dark", "Docs search MCP", height=1040),
    Shot(
        "console-portal-handoff-light",
        "console",
        "/",
        "light",
        "Open end-user portal",
        height=800,
        console_access=True,
    ),
    Shot(
        "console-portal-handoff-dark",
        "console",
        "/",
        "dark",
        "Open end-user portal",
        height=800,
        console_access=True,
    ),
    # Capability galleries: light shots sit in the README's left column and dark in its right.
    Shot(
        "console-gateways",
        "console",
        "/gateways",
        "light",
        "Partner Gateway",
        actions=OPEN_GATEWAY,
        height=1600,
    ),
    Shot(
        "console-government-gateway",
        "console",
        "/gateways",
        "light",
        "Contoso Government Gateway",
        actions=(click_button("Contoso Government Gateway"), wait_for_text("Read-only")),
        height=1600,
    ),
    Shot(
        "console-gateway-overview",
        "console",
        "/gateways",
        "dark",
        "Contoso AI Gateway",
        actions=OPEN_GATEWAY,
        height=1600,
    ),
    Shot(
        "console-gateway-apis",
        "console",
        "/gateways",
        "light",
        "Contoso AI Gateway",
        actions=(
            *OPEN_GATEWAY,
            click_tab("APIs and endpoints"),
            scroll_to_text("Read-only · Synced from APIM.", margin=110),
        ),
        height=1300,
    ),
    Shot(
        "console-models",
        "console",
        "/models",
        "dark",
        "GPT-4o mini",
        actions=(click_button("GPT-4o mini"),),
        height=1100,
    ),
    Shot(
        "console-catalog-summary-review",
        "console",
        "/models",
        "light",
        "GPT-4o mini",
        actions=(
            click_button("GPT-4o mini"),
            click_button("Edit catalog summary for GPT-4o mini"),
            fill_textbox(
                "Catalog summary (optional)",
                "Use for internal drafting and knowledge-search workflows. "
                "Review generated content before sharing it.",
            ),
            click_button("Review summary"),
            wait_for_text("What will change"),
        ),
        height=1200,
    ),
    Shot(
        "console-register-key-endpoint",
        "console",
        "/models?register=1",
        "light",
        "Register model endpoint",
        # Filled in and never submitted, so the estate is unchanged for the shots after it.
        actions=(
            click_tab("Azure AI with an API key"),
            fill_textbox("Endpoint URL", PARTNER_FOUNDRY_URL),
            # Masked in the field, as every pasted key is.
            fill_labelled(r"^API key", PARTNER_FOUNDRY_DEMO_KEY),
            fill_text("Deployment 1 name", "claude-sonnet-4-5"),
            fill_text("Deployment 1 model", "claude-sonnet-4-5"),
            click_button("Add a deployment"),
            fill_text("Deployment 2 name", "gpt-4-1-mini"),
            fill_text("Deployment 2 model", "gpt-4.1-mini"),
            select_option("Deployment 2 API", "Azure OpenAI"),
            fill_textbox("Display name", "Fabrikam partner Foundry"),
        ),
        height=1240,
    ),
    Shot(
        "console-key-endpoint",
        "console",
        "/models?tab=endpoints",
        "dark",
        "Fabrikam partner Foundry",
        actions=(
            click_button("Fabrikam partner Foundry"),
            wait_for_text("The endpoint accepts the key"),
            scroll_to_text("The endpoint accepts the key", margin=140),
        ),
        # Include dated key/gateway evidence and the declared deployments.
        height=1950,
    ),
    Shot(
        "console-endpoint-evidence",
        "console",
        "/models?tab=endpoints",
        "light",
        "Contoso AI Lab",
        actions=(
            click_button("Contoso AI Lab"),
            wait_for_text("MOSAIC access check out of date"),
        ),
        height=2200,
    ),
    Shot(
        "console-deployment-readiness",
        "console",
        "/models?tab=endpoints",
        "dark",
        "Model endpoints",
        actions=(show_deployment_readiness,),
        height=1200,
    ),
    Shot(
        "console-model-discovery",
        "console",
        "/models?tab=endpoints",
        "light",
        "Model endpoints",
        actions=(
            click_button("Contoso Azure OpenAI"),
            click_button("Model discovery"),
            wait_for_text("New catalog version"),
            wait_for_text("No longer listed"),
            wait_for_text("Deployment only"),
        ),
        height=1240,
    ),
    Shot(
        "console-model-discovery-government",
        "console",
        "/models?tab=endpoints",
        "light",
        "Model endpoints",
        actions=(
            click_button("Contoso Government Azure OpenAI"),
            click_button("Model discovery"),
            click_button(re.compile(r"gpt-4\.1")),
            wait_for_text("Azure account catalog · usgovvirginia · Azure Government"),
        ),
        height=1240,
    ),
    Shot(
        "console-model-discovery-draft",
        "console",
        "/models?tab=endpoints",
        "dark",
        "Model endpoints",
        actions=(
            click_button("Contoso Azure OpenAI"),
            click_button("Model discovery"),
            click_button(re.compile(r"New or changed")),
            click_button(re.compile(r"gpt-4\.1")),
            wait_for_text("Cost centers to give access"),
            wait_for_text("Draft saved"),
        ),
        height=1240,
    ),
    Shot(
        "console-model-classes",
        "console",
        "/models?tab=classes",
        "light",
        "models have no class",
        actions=(wait_for_text("Suggested:"),),
        height=1320,
    ),
    Shot(
        "console-new-models",
        "console",
        "/models?tab=newModels",
        "light",
        "What was found",
        actions=(
            click_button(re.compile(r"gpt-4\.1")),
            wait_for_text("A plan is ready"),
            wait_for_text("Checked for this plan"),
            wait_for_text("AI summary"),
        ),
        height=1680,
    ),
    Shot(
        "console-new-model-stopped",
        "console",
        "/models?tab=newModels",
        "dark",
        "What was found",
        actions=(
            click_button(re.compile(r"Phi-4-mini-instruct")),
            wait_for_text("So it is waiting for you"),
        ),
        height=1240,
    ),
    Shot(
        "console-onboarding-policies",
        "console",
        "/models?tab=newModels&view=policies",
        "dark",
        "Onboarding policies",
        actions=(
            click_button(re.compile(r"Foundry open models")),
            wait_for_text("Production is allowed"),
        ),
        height=1240,
    ),
    Shot(
        "console-onboarding-policy-limits",
        "console",
        "/models?tab=newModels&view=policies",
        "light",
        "Onboarding policies",
        actions=(
            click_button(re.compile(r"Foundry open models")),
            click_button("Edit"),
            wait_for_text("Today this"),
            click_button("Change safety limits"),
            wait_for_text("Allow this policy to deploy on production endpoints"),
        ),
        height=1300,
    ),
    Shot(
        "console-deploy-model",
        "console",
        "/models?tab=endpoints",
        "light",
        "Model endpoints",
        actions=(configure_model_deployment,),
        height=1950,
    ),
    Shot(
        "console-deploy-model-review",
        "console",
        "/models?tab=endpoints",
        "dark",
        "Model endpoints",
        actions=(
            configure_model_deployment,
            click_button("Review deployment"),
            wait_for_text("Create one billable Azure deployment"),
        ),
        height=1450,
    ),
    Shot(
        "console-pools",
        "console",
        "/pools",
        "light",
        "Claude evaluation",
        actions=(click_button("Anthropic Claude"),),
        height=1000,
    ),
    Shot(
        "console-pool-detail",
        "console",
        "/pools",
        "dark",
        "Anthropic Claude",
        actions=(
            click_button("Anthropic Claude"),
            click_button("Collapse Pools sections"),
            click_tab("Models and deployments"),
            scroll_to_text("served by 5 active deployments", margin=160),
        ),
        # Include each model's public summary and its private deployment details.
        height=1650,
    ),
    Shot(
        "console-pool-access",
        "console",
        "/pools",
        "light",
        "Anthropic Claude",
        # The governed Claude pool's access card: how callers sign in, the grants the gateway
        # enforces on each model, and the cost center's pooled quota.
        actions=(
            click_button("Anthropic Claude"),
            click_button("Collapse Pools sections"),
            click_tab("Access and connection"),
            wait_for_text("Grants in force"),
            scroll_to_text("Who can call it", margin=110),
        ),
        # Include authentication, grants, and pooled quotas in the selected detail.
        height=1500,
    ),
    Shot(
        "console-pool-health",
        "console",
        "/pools",
        "dark",
        "Anthropic Claude",
        # The Claude pool's last day from its attempt traces: how calls to each model ended, and
        # how each deployment answered, with North Central US throttling Opus and tripping its
        # breaker while the other regions take the retries.
        actions=(
            click_button("Anthropic Claude"),
            click_button("Collapse Pools sections"),
            click_tab("Health"),
            wait_for_text("Breaker tripped"),
            scroll_to_text("calls to each model ended", margin=168),
        ),
        # Include both models' deployment attempts and the health footnote.
        height=1500,
    ),
    Shot(
        "console-pool-editor",
        "console",
        "/pools?tab=suggestions",
        "light",
        "Suggested pools",
        # Create pool on the Claude Haiku 4.5 suggestion opens the editor with the deployments the
        # gateway can use. The shot never saves the pool, so the estate is unchanged for the shots
        # after it.
        actions=(
            click_button("Anthropic"),
            click_button("Create pool for Anthropic on Contoso AI Gateway"),
            wait_for_text("Create a model pool"),
            click_tab("3. Models"),
            wait_for_text("Name callers send"),
        ),
        height=1200,
    ),
    Shot(
        "console-pool-fallback",
        "console",
        "/pools?tab=suggestions",
        "dark",
        "Suggested pools",
        # The same never-saved editor as console-pool-editor, as a fallback chain: Claude Haiku 4.5
        # first, then Claude Sonnet 4.5 when every Haiku deployment is throttled or failing.
        actions=(
            click_button("Anthropic"),
            click_button("Create pool for Anthropic on Contoso AI Gateway"),
            wait_for_text("Create a model pool"),
            click_tab("2. Routing"),
            choose_fallback_chain,
            click_tab("3. Models"),
            wait_for_text("Name callers send"),
            select_option("Fall back to", "claude-sonnet-4-5"),
            click_button("Add fallback model"),
            wait_for_text("Tier 2 · claude-sonnet-4-5"),
        ),
        # Tall enough to show both tiers and the Fall back to control below them.
        height=1720,
    ),
    Shot(
        "console-endpoint-pools",
        "console",
        "/models?tab=endpoints",
        "dark",
        "Model endpoints",
        # The selected endpoint serves both pools. Focus on their dependency summaries.
        actions=(
            click_button("Contoso AI Foundry"),
            wait_for_text("Used by pools"),
            scroll_to_text("Used by pools", margin=110),
        ),
        # Tall enough to end just below the card listing the pools.
        height=1080,
    ),
    Shot(
        "console-mcps",
        "console",
        "/mcps",
        "light",
        "Contoso Docs Search",
        actions=(click_button("Contoso Docs Search"),),
        height=1500,
    ),
    Shot(
        "console-apis",
        "console",
        "/apis",
        "light",
        "Orders API",
        actions=(click_button("Orders API"), wait_for_text("Fulfilment partner")),
        height=1000,
    ),
    Shot(
        "console-api-detail",
        "console",
        "/apis",
        "dark",
        "Service status",
        actions=(
            click_button("Service status"),
            wait_for_text("Nightly monitoring"),
            open_disclosure("1 operation"),
            open_disclosure("Technical details"),
        ),
        height=1240,
    ),
    Shot(
        "console-api-adopt",
        "console",
        "/apis?mode=import",
        "light",
        "Shipping rates",
        actions=(
            choose_import_gateway("Contoso AI Gateway"),
            wait_for_text("Already imported"),
            check_box("Import Shipping rates"),
            wait_for_text("1 selected"),
        ),
        height=1080,
    ),
    Shot(
        "console-identity",
        "console",
        "/identity?tab=agents",
        "dark",
        "Market Research Agent",
        actions=(click_button("Market Research Agent"),),
        height=1000,
    ),
    Shot(
        "console-people-search",
        "console",
        "/identity?tab=users",
        "light",
        "Megan Bowen",
        actions=(
            click_button("Add person"),
            fill_text("Directory search", "hen"),
            click_button("Select Henrietta Mueller"),
            wait_for_text("Selected:"),
        ),
        height=1000,
    ),
    Shot(
        "console-identity-detail",
        "console",
        "/identity?tab=agents",
        "dark",
        "Market Research Agent",
        actions=(
            click_button("Market Research Agent"),
            wait_for_text("Edit local metadata"),
        ),
        height=1000,
    ),
    Shot(
        "console-directory-picker",
        "console",
        "/identity?tab=agents",
        "light",
        "Market Research Agent",
        actions=(
            # The onboarding workspace starts with the directory search set to agents.
            click_button("Add agent"),
            fill_text("Directory search", "agent"),
            wait_for_text("Benefits Bot Agent"),
            click_button("Select Benefits Bot Agent"),
        ),
        height=1040,
    ),
    Shot(
        "console-security-group-members",
        "console",
        "/identity?tab=security-groups",
        "dark",
        "Entra security groups",
        actions=(
            fill_text("Filter by label, detail, object ID, or kind", "AI Model Users"),
            click_button("AI Model Users"),
            wait_for_text("Security group members"),
            wait_for_text("Market Research Agent"),
            scroll_to_text("Security group members", margin=110),
        ),
        height=1300,
    ),
    Shot(
        "console-entitlements",
        "console",
        "/entitlements",
        "light",
        "Contoso Support Copilot",
        actions=(select_first_resource("Grants"),),
        height=1100,
    ),
    Shot(
        "console-grant-call-quota",
        "console",
        "/entitlements",
        "dark",
        "Grants",
        actions=(
            select_first_resource("Grants"),
            click_button("Edit grant"),
            wait_for_text("Edit grant"),
            fill_text("Call quota", "1000"),
            select_option("Call quota period", "Weekly"),
            wait_for_text("Decision summary"),
            wait_for_text("UTC weeks start Monday at 00:00."),
        ),
        height=1700,
    ),
    Shot(
        "console-gateway-limit-refusal",
        "console",
        "/entitlements",
        "light",
        "Grants",
        actions=(preview_gateway_limit_refusal,),
        height=1900,
    ),
    Shot(
        "console-access-requests",
        "console",
        "/entitlements?tab=requests",
        "light",
        "Requests",
        actions=(select_form_request, wait_for_text("Their answers")),
        height=1420,
    ),
    Shot(
        "console-access-request-approval",
        "console",
        "/entitlements?tab=requests",
        "light",
        "Requests",
        actions=(
            select_resource_request,
            click_button("Approve"),
            wait_for_text("Approve access request"),
            wait_for_text("Label for new registration"),
            fill_text("Call quota", "1000"),
            select_option("Call quota period", "Weekly"),
        ),
        height=2100,
    ),
    Shot(
        "console-bulk-approval",
        "console",
        "/entitlements?tab=requests",
        "dark",
        "Requests",
        actions=(
            review_demo_requests,
            wait_for_text("Compatible shared limits"),
            fill_text("Call quota", "1000"),
            select_option("Call quota period", "Weekly"),
        ),
        height=2400,
    ),
    Shot(
        "console-request-form-authoring", "console", "/entitlements?tab=requestForm",
        "light", "Request form",
        actions=(click_button("Edit request form"), wait_for_text("Define questions")),
        height=3900,
    ),
    Shot(
        "console-request-form-review", "console", "/entitlements?tab=requests",
        "light", "Requests", actions=(review_form_request,), height=2200,
    ),
    Shot(
        "console-request-form-bulk", "console", "/entitlements?tab=requests",
        "dark", "Requests", actions=(review_form_requests,), height=3020,
    ),
    Shot(
        "console-approval-policy",
        "console",
        "/entitlements?tab=approvalPolicies",
        "light",
        "Synthetic data in production",
        actions=(open_answer_policy,),
        height=1120,
    ),
    Shot(
        "console-approval-policy-answers",
        "console",
        "/entitlements?tab=approvalPolicies",
        "light",
        "Synthetic data in production",
        actions=(
            open_answer_policy,
            click_button("Edit which answers are ok"),
            wait_for_text("OK if they picked:"),
        ),
        height=1200,
    ),
    Shot(
        "console-approval-policy-preview",
        "console",
        "/entitlements?tab=approvalPolicies",
        "light",
        "Synthetic data in production",
        actions=(
            open_answer_policy,
            click_button("See preview"),
            wait_for_text("All the answers are OK."),
        ),
        height=1200,
    ),
    Shot(
        "console-notification-inbox",
        "console",
        "/notifications",
        "dark",
        "Administrator notifications",
        actions=(select_first_resource("Notifications"),),
        height=1150,
    ),
    Shot(
        "console-notification-preferences",
        "console",
        "/profile",
        "light",
        "Personal notifications",
        actions=(click_button("Edit preferences"),),
        height=2070,
    ),
    Shot(
        "console-notification-readiness",
        "console",
        "/settings?tab=notifications&notificationView=health",
        "dark",
        "Notification readiness",
        actions=(wait_for_text("Refresh checks"),),
        height=2200,
    ),
    Shot(
        "console-model-access-settings",
        "console",
        "/entitlements?tab=settings",
        "dark",
        "Published model",
        actions=(select_option("Published model", "GPT-4o"),),
        height=1250,
    ),
    Shot(
        "console-overlapping-grants",
        "console",
        "/entitlements?tab=effective",
        "dark",
        "Overlapping grants",
        actions=(scroll_to_text("Overlapping grants", margin=64),),
        # Tall enough to include the group-versus-group entries after the direct-grant ones.
        height=1384,
    ),
    Shot(
        "console-cost-centers",
        "console",
        "/cost-centers",
        "light",
        "Customer Insights",
        actions=(click_button("Customer Insights"),),
        height=1350,
    ),
    Shot(
        "console-cost-center-attribution",
        "console",
        "/cost-centers?tab=attribution",
        "light",
        "When a call names no cost center",
        # Checking reads the last applied policy. Nothing here is saved.
        actions=(check_who_pays("Megan Bowen", "GPT-4o"),),
        height=1900,
    ),
    Shot(
        "console-analytics-tags",
        "console",
        "/analytics?tab=tags&splitBy=department",
        "light",
        "Cost by Department",
        height=1100,
    ),
    Shot(
        "console-tags",
        "console",
        "/cost-centers?tab=tags",
        "light",
        "Your tags",
        # A page of its own, with the new-tag form open. Nothing here is saved.
        actions=(
            click_button("Add a tag"),
            fill_textbox("Name", "Region"),
            fill_textbox("Token claim", "ctry"),
            fill_textbox("Try a value", "United Kingdom"),
            wait_for_text("united-kingdom"),
        ),
        height=1390,
    ),
    Shot(
        "console-cost-center-detail",
        "console",
        "/cost-centers",
        "dark",
        "Customer Insights",
        actions=(
            click_button("Customer Insights"),
            click_tab("Members"),
            wait_for_list("Direct Entra members"),
            wait_for_text("Directory operations"),
        ),
        height=1850,
    ),
    Shot(
        "console-cost-center-access",
        "console",
        "/cost-centers",
        "light",
        "Customer Insights",
        actions=(
            click_button("Customer Insights"),
            click_tab("Resource access"),
            wait_for_list("Exact resource offerings"),
            click_button("GPT-4o mini"),
            wait_for_text("Saved resource caller configuration"),
        ),
        height=1900,
    ),
    Shot(
        "console-cost-center-setup",
        "console",
        "/cost-centers",
        "dark",
        "Knowledge Engineering",
        actions=(
            click_button("Knowledge Engineering"),
            click_button("Finish group setup"),
            wait_for_text("Edit Knowledge Engineering"),
        ),
        height=1800,
    ),
    Shot(
        "console-cost-center-request-review",
        "console",
        "/entitlements?tab=requests",
        "light",
        "Responsible AI evaluation",
        actions=(review_cost_center_request,),
        height=1950,
    ),
    Shot(
        "console-cost-center-membership-review",
        "console",
        "/entitlements?tab=requests",
        "light",
        "Customer Support",
        actions=(review_cost_center_membership,),
        height=1400,
    ),
    Shot(
        "console-cost-center-self-service",
        "console",
        "/settings?tab=costCenters",
        "dark",
        "Allow cost-center creation requests",
        height=1200,
    ),
    Shot(
        "console-mcp-publish",
        "console",
        "/mcps",
        "light",
        "Published MCP servers",
        actions=(
            click_button("Contoso Docs Search"),
            click_button("Review changes"),
            wait_for_text("Impact of applying"),
        ),
        height=1400,
    ),
    Shot(
        "console-unpublish-review",
        "console",
        "/models",
        "light",
        "GPT-4o mini",
        # Unpublish on the first row, GPT-4o, plans the unpublish and opens its review. The shot
        # never confirms it.
        actions=(
            select_first_resource("Published models"),
            click_detail_menu_action("Unpublish"),
            wait_for_text("Who loses access"),
        ),
        height=1400,
    ),
    Shot(
        "console-budgets",
        "console",
        "/cost-centers",
        "dark",
        "Customer Support",
        # Customer Support's budget, past its limit and blocked: the gateway refusing its calls and
        # this month's emails, beside the amount, thresholds, recipients, and action.
        actions=(
            click_button("Customer Support"),
            click_tab("Budget"),
            wait_for_text("Refusing calls"),
            scroll_to_text("A monthly amount in US dollars", margin=110),
        ),
        height=1200,
    ),
    Shot(
        "console-role-budgets",
        "console",
        "/cost-centers",
        "light",
        "General",
        # General's roles: each role's amounts per person, and where everyone stands, with only the
        # person who used theirs up blocked.
        actions=(
            click_button(re.compile("^General")),
            click_tab("Budget"),
            wait_for_text("People ("),
            scroll_to_text("Budgets by role", margin=100),
        ),
        height=1100,
    ),
    Shot(
        "console-analytics-filters",
        "console",
        "/analytics",
        "light",
        "Filters",
        actions=(click_button("Filters"),),
        height=1000,
    ),
    Shot(
        "console-request-notifications",
        "console",
        "/dashboard",
        "light",
        "MOSAIC groups",
        actions=(*DASHBOARD_LOADED, click_button(re.compile(r"^Pending approvals"))),
        height=1000,
    ),
    Shot(
        "console-new-cost-center",
        "console",
        "/cost-centers?mode=new",
        "dark",
        "New cost center",
        actions=(preview_cost_center_creation,),
        height=1900,
    ),
    Shot(
        "console-analytics",
        "console",
        "/analytics",
        "dark",
        "Contoso Support Copilot",
        # Tall enough for the trend, the three rankings, and the gateway health below them.
        height=1500,
    ),
    Shot(
        "console-analytics-cost",
        "console",
        "/analytics?tab=cost",
        "light",
        "Month-end forecast",
        # Tall enough for this month's spend, the trend, and the cost of each model and deployment.
        height=1700,
    ),
    Shot(
        "console-pricing",
        "console",
        "/pricing",
        "dark",
        "priced today.",
        # One model version's prices, where the demo's scheduled GPT-4o rate shows as a change.
        actions=(fill_text("Find a model", "2024-11-20"), wait_for_text("Changes ")),
        height=1300,
    ),
    Shot(
        "console-billing-data",
        "console",
        "/pricing?tab=billing",
        "light",
        "fictional-amortized-draft.csv",
        actions=(wait_for_text("Claude, production workspace"),),
        width=1800,
        height=1600,
    ),
    Shot(
        "console-anthropic-billing",
        "console",
        "/pricing?tab=billing",
        "light",
        "Connected billing sources",
        actions=(fill_anthropic_billing,),
        height=1940,
    ),
    Shot(
        "console-anthropic-billing-edit",
        "console",
        "/pricing?tab=billing",
        "dark",
        "Claude, production workspace",
        actions=(edit_anthropic_billing,),
        height=1000,
    ),
    Shot(
        "console-pricing-catalog",
        "console",
        "/pricing?tab=catalog",
        "light",
        "is ready to review",
        actions=(wait_for_text("Signed by MOSAIC"), wait_for_text("changed. Published")),
        width=1400,
        height=900,
    ),
    Shot(
        "console-pricing-catalog-review",
        "console",
        "/pricing?tab=catalog",
        "dark",
        "is ready to review",
        actions=(
            lambda page: page.get_by_role("button", name="Review", exact=True).click(),
            wait_for_text("MOSAIC prices, version"),
            lambda page: page.get_by_role("table", name="Price changes", exact=True).wait_for(),
        ),
        width=1400,
        height=1050,
    ),
    Shot(
        "console-billing-review",
        "console",
        "/pricing?tab=billing",
        "dark",
        "fictional-amortized-draft.csv",
        actions=(
            lambda page: (
                page.get_by_role("table", name="Billing runs", exact=True)
                .get_by_role("row")
                .filter(has_text="Ready for review")
                .get_by_role("button", name="Review & publish", exact=True)
                .click()
            ),
            wait_for_text("Normalized billing evidence"),
        ),
        width=1800,
        height=2100,
    ),
    Shot(
        "console-analytics-consumers",
        "console",
        "/analytics?tab=consumers",
        "light",
        "Contoso Support Copilot",
        height=1300,
    ),
    Shot(
        "console-analytics-mcp-model-use",
        "console",
        "/analytics?tab=consumers",
        "dark",
        "Contoso Support Copilot",
        # The people the Docs Search server's model calls were made for, below the consumers that
        # already count those calls as its own, and the references MOSAIC couldn't use.
        actions=(
            wait_for_text("Docs Search service"),
            # Below the sticky top bar, with the card's heading above its description.
            scroll_to_text("Model calls an MCP server", margin=150),
        ),
        height=760,
    ),
    Shot(
        "console-analytics-limits",
        "console",
        "/analytics?tab=limits",
        "dark",
        "Invoice Reconciliation Agent",
        height=1100,
    ),
    Shot(
        "console-gateway-telemetry",
        "console",
        "/gateways",
        "light",
        "Contoso AI Gateway",
        actions=(
            *OPEN_GATEWAY,
            wait_for_text(TELEMETRY_READY),
            scroll_to_text(TELEMETRY_READY, margin=110),
        ),
        height=1200,
    ),
    Shot(
        "console-analytics-reliability",
        "console",
        "/analytics?tab=reliability",
        "dark",
        "No grant for this caller",
        height=1200,
    ),
    Shot(
        "console-environments", "console", "/settings", "light", "needs classification", height=1178
    ),
    Shot(
        "console-appearance",
        "console",
        "/settings?tab=appearance",
        "dark",
        "Organization colors",
        actions=(
            # A person's own colors stay in the browser, so saving them changes nothing in the
            # shared demo API. The organization's colors are left as they are.
            fill_textbox("Accent", "#f0603f"),
            fill_textbox("Page background", "#160b08"),
            fill_textbox("Panels", "#2a1611"),
            fill_textbox("Borders", "#5a3329"),
            fill_textbox("Text", "#fdf3ef"),
            fill_textbox("Secondary text", "#e0b9ad"),
            click_button("Save and use my colors"),
            wait_for_text("Preference: custom. Resolved theme: dark."),
            scroll_to_text("Your custom colors", margin=96),
        ),
        height=1000,
    ),
    Shot(
        "console-azure-connections",
        "console",
        "/settings?tab=connections",
        "dark",
        "Government management",
        height=1100,
    ),
    Shot(
        "console-environment-findings",
        "console",
        "/settings?tab=findings",
        "dark",
        "Findings",
        height=924,
        actions=(wait_for_text("Limitations:"), scroll_to_text("Findings", margin=80)),
    ),
    Shot(
        "console-runtime-configuration",
        "console",
        "/settings?tab=runtime",
        "light",
        "Directory lookup is enabled with Entra authentication",
        height=1900,
    ),
    Shot(
        "console-directory-verification",
        "console",
        "/identity?tab=security-groups",
        "light",
        "Entra security groups",
        actions=(
            fill_text("Filter by label, detail, object ID, or kind", "AI Model Users"),
            click_button("AI Model Users"),
            wait_for_text("Complete group-read verification"),
            click_button("Verify complete group read"),
            wait_for_text("Every transitive-members page was read successfully"),
            scroll_to_text("Complete group-read verification", margin=110),
        ),
        height=1200,
    ),
    Shot(
        "console-email-settings",
        "console",
        "/settings?tab=notifications&notificationView=email",
        "light",
        "Microsoft Graph email",
        actions=(
            click_button("Check email access"),
            wait_for_text("Mailbox send authorization"),
        ),
        height=1740,
    ),
    Shot(
        "console-teams-shared",
        "console",
        "/settings?tab=notifications&notificationView=teams",
        "light",
        "Shared Teams destinations",
        actions=(
            click_button("Workflow requiring attention"),
            wait_for_text("Who can fix it: Azure administrator"),
        ),
        height=1930,
    ),
    Shot(
        "console-teams-private",
        "console",
        "/settings?tab=notifications&notificationView=personalTeams",
        "dark",
        "My private Teams access",
        actions=(
            click_button("Check my Teams access"),
            wait_for_text("The runtime acquired a Bot Connector token without sending."),
        ),
        height=1800,
    ),
    Shot(
        "portal-notifications",
        "portal",
        "/notifications",
        "light",
        "Your persistent inbox",
        actions=(wait_for_text("Mark read"),),
        height=1280,
    ),
    Shot(
        "portal-notification-preferences",
        "portal",
        "/notification-preferences",
        "dark",
        "Categories & channels",
        height=1800,
    ),
    Shot(
        "portal-notification-digests",
        "portal",
        "/notification-preferences",
        "light",
        "Categories & channels",
        actions=(scroll_to_text("Digest schedules", margin=105),),
        height=1430,
    ),
    Shot(
        "portal-custom-colors",
        "portal",
        "/catalog",
        "light",
        "Docs search MCP",
        actions=(
            open_custom_colors,
            # A draft only: the dialog is never saved, so the portal behind it keeps its colors.
            fill_textbox("Accent", "#0f9d8a"),
            fill_textbox("Page background", "#e9f5f2"),
            fill_textbox("Borders", "#bfd9d3"),
        ),
    ),
    Shot(
        "portal-request-access",
        "portal",
        "/catalog",
        "light",
        "Docs search MCP",
        actions=(
            click_button("View access options for gpt-4o-mini"),
            select_access_offering("Azure Commercial"),
            select_option("Cost center for GPT-4o mini", "General"),
            wait_for_text("governance questions apply"),
        ),
        height=1100,
    ),
    Shot(
        "portal-request-form", "portal", "/catalog", "light", "Docs search MCP",
        actions=(draft_governance_request,), height=1780,
    ),
    Shot(
        "portal-request-form-questions", "portal", "/catalog", "light", "Docs search MCP",
        actions=(fill_governance_questions,), height=1900,
    ),
    Shot(
        "portal-access",
        "portal",
        "/access",
        "light",
        "My access",
        # Megan's GPT-4o grant under Customer Insights, the first applied model grant on the page.
        actions=(
            open_grant_connection("gpt-4o", "Customer Insights"),
            wait_for_text("Base URL"),
        ),
    ),
    Shot(
        "portal-connection-cost-center",
        "portal",
        "/access",
        "light",
        "My access",
        # Megan's own GPT-4o grant under General: the cost-center header and token call sample.
        actions=(
            open_grant_connection("gpt-4o", "General"),
            wait_for_text("Cost center header"),
            scroll_to_text("Cost center header", margin=96),
        ),
        height=1240,
    ),
    Shot(
        "portal-cost-center-header",
        "portal",
        "/access",
        "dark",
        "My access",
        # The same grant, with what the header does for Megan and who pays without it.
        actions=(
            open_grant_connection("gpt-4o", "General"),
            wait_for_text("Cost center header"),
            scroll_to_text("Cost center header", margin=96),
            explain_cost_center_header,
        ),
        height=1000,
    ),
    Shot(
        "portal-pool-connection",
        "portal",
        "/access",
        "dark",
        "My access",
        # Authentication, the key also used for Claude Opus 4.5, and call samples. Nothing names
        # the pool, its deployments, or their regions.
        actions=(
            open_grant_connection("claude-sonnet-4-5", "Customer Insights"),
            wait_for_text("This key also works for"),
            scroll_to_text("Authentication", margin=24),
        ),
        # The shared-key note and the curl and Python examples.
        height=1700,
    ),
    Shot(
        "portal-mcp-connection",
        "portal",
        "/access",
        "dark",
        "Applied to APIM",
        actions=(
            open_automatic_access("Contoso Docs Search", "Customer Insights", connection=True),
            wait_for_text("VS Code"),
            scroll_to_text("Server URL", margin=110),
        ),
        height=1240,
    ),
    Shot(
        "portal-government-connection",
        "portal",
        "/access",
        "light",
        "My access",
        actions=(
            open_grant_connection("gpt-4o-mini", "General", cloud="Azure Government"),
            wait_for_text("Authentication"),
        ),
        height=1680,
    ),
    Shot(
        "portal-government-mcp-connection",
        "portal",
        "/access",
        "dark",
        "My access",
        actions=(
            open_grant_connection("Government Docs Search", "General", cloud="Azure Government"),
            wait_for_text("VS Code"),
        ),
        height=1800,
    ),
    Shot(
        "portal-requests",
        "portal",
        "/requests?status=pending",
        "dark",
        "Responsible AI evaluation",
        actions=(
            click_button(re.compile(r"^View submitted answers")),
            wait_for_text("Recorded form v3"),
        ),
        height=2100,
    ),
    Shot(
        "portal-cost-center-request",
        "portal",
        "/cost-centers/new",
        "light",
        "Suggest an existing Entra group",
        actions=(
            fill_textbox("Name", "Responsible AI evaluation"),
            fill_textbox("Code (optional)", "RAI-620"),
            fill_textbox(
                "Description (optional)",
                "Safety reviews and release evaluations for our AI services.",
            ),
            fill_textbox(
                "Purpose / justification",
                "Give evaluators governed model access and keep their testing costs separate.",
            ),
            fill_textbox(
                "Suggested group object ID (optional)", EXTRA_DIRECTORY_OBJECTS[-1].object_id
            ),
            fill_textbox("Technical contact (optional)", "Lidia Holloway"),
        ),
        height=1450,
    ),
    Shot(
        "portal-approval-queue", "portal", "/managed-cost-centers?tab=approvals", "light",
        "Customer Support",
        actions=(wait_for_text("GPT-4o mini"),),
        delegated_reviewer=True,
    ),
    Shot(
        "portal-approval-review", "portal", "/managed-cost-centers?tab=approvals", "light",
        "Customer Support",
        actions=(
            click_link("GPT-4o mini"),
            wait_for_text("Recorded form v3"),
            wait_for_text("Boundary & effect"),
        ),
        height=1400, delegated_reviewer=True,
    ),
    Shot(
        "portal-my-cost-centers",
        "portal",
        "/cost-centers",
        "light",
        "Customer Insights",
        height=1100,
    ),
    Shot(
        "portal-find-cost-centers",
        "portal",
        "/cost-centers?view=discover",
        "dark",
        "Claims Operations",
        height=1250,
    ),
    Shot(
        "portal-cost-center-join",
        "portal",
        "/cost-centers?view=discover",
        "light",
        "Claims Operations",
        actions=(
            lambda page: page.get_by_role("link", name="Request to join", exact=True).first.click(),
            fill_textbox(
                "Purpose / justification",
                "Review claims triage and evaluate the team's governed AI offerings.",
            ),
        ),
        height=1100,
    ),
    Shot(
        "portal-cost-center-membership-status",
        "portal",
        "/requests?kind=costCenterMembership&status=completed",
        "dark",
        "Membership confirmed",
        height=1100,
    ),
    Shot(
        "portal-cost-center-request-status",
        "portal",
        "/requests?kind=costCenter&status=completed",
        "dark",
        "Knowledge Engineering",
        actions=(
            wait_for_text("Approval and access are separate"),
            wait_for_text("Group setup required"),
        ),
        height=1050,
    ),
    Shot(
        "portal-automatic-access",
        "portal",
        "/access",
        "light",
        "My access",
        actions=(open_automatic_access("Contoso Docs Search", "Customer Insights"),),
        height=1100,
    ),
    # Tall enough for the budget banner, the figures, the daily trend, and the last 24 hours.
    Shot("portal-usage", "portal", "/usage", "light", "Busiest resource", height=1700),
    Shot(
        "portal-usage-resources",
        "portal",
        "/usage?tab=resources",
        "dark",
        "By resource",
        # Each of Megan's cost centers' totals this month, then her own usage by resource.
        actions=(),
        height=1900,
    ),
    Shot(
        "portal-usage-breakdowns",
        "portal",
        "/usage?tab=breakdowns",
        "light",
        "Cost centers",
        actions=(scroll_to_text("Each cost center's total this month", margin=150),),
        height=1100,
    ),
    # Customer Insights, which Megan charges, has used most of its budget, and blocks at 100%.
    Shot(
        "portal-budget-banner", "portal", "/access", "light", "near its monthly budget", height=720
    ),
    Shot(
        "console-register-bedrock", "console", "/models?register=1", "light",
        "Register model endpoint",
        actions=(click_tab("AWS Bedrock"),), height=1500,
    ),
    Shot(
        "console-register-bedrock-government", "console", "/models?register=1", "light",
        "Register model endpoint",
        actions=(click_tab("AWS Bedrock"), register_for_government_gateways), height=1500,
    ),
    Shot(
        "console-register-anthropic", "console", "/models?register=1", "light",
        "Register model endpoint",
        # Filled in and never submitted.
        actions=(
            click_tab("Anthropic API"),
            fill_labelled(r"^Anthropic API key", ANTHROPIC_DEMO_KEY),
            fill_text("Model 1 ID", "claude-opus-5-6"),
            click_button("Add a model"),
            fill_text("Model 2 ID", "claude-sonnet-5-6"),
            fill_textbox("Display name", "Claude research"),
        ),
        height=1500,
    ),
    Shot(
        "console-register-anthropic-government", "console", "/models?register=1", "light",
        "Register model endpoint",
        actions=(click_tab("Anthropic API"), register_anthropic_for_government_gateways),
        height=1500,
    ),
    Shot(
        "console-register-anthropic-keyless", "console", "/models?register=1", "light",
        "Register model endpoint",
        # Fictional settings, filled in and never submitted.
        actions=(
            click_tab("Anthropic API"),
            check_option("radio", "Without a key, using the gateway\u2019s Azure identity"),
            fill_labelled(r"^Anthropic organization ID", "00000000-1111-2222-3333-444444444444"),
            fill_labelled(r"^Sign-in rule ID", "fdrl_01Fictional"),
            fill_labelled(r"^Microsoft Entra application ID URI", "api://fictional-anthropic"),
            check_option("checkbox", "Contoso AI Gateway"),
            fill_text("Model 1 ID", "claude-opus-5-6"),
            fill_textbox("Display name", "Claude research"),
        ),
        height=1760,
    ),
    Shot(
        "console-register-openai", "console", "/models?register=1", "light",
        "Register model endpoint", actions=REGISTER_OPENAI, height=1480,
    ),
    Shot(
        "console-register-openai-mobile", "console", "/models?register=1", "dark",
        "Register model endpoint", actions=REGISTER_OPENAI, width=390, height=2100,
    ),
    Shot(
        "console-register-openai-keyless", "console", "/models?register=1", "light",
        "Register model endpoint",
        # Fictional settings, filled in and never submitted.
        actions=(
            click_tab("OpenAI API"),
            check_option("radio", "Without a key, using the gateway\u2019s Azure identity"),
            fill_labelled(r"^OpenAI identity provider ID", "wip_01Fictional"),
            fill_labelled(r"^Microsoft Entra application ID URI", "api://fictional-openai"),
            check_option("checkbox", "Contoso AI Gateway"),
            fill_labelled(r"^Service account ID for Contoso AI Gateway", "svc_acct_01Fictional"),
            fill_text("Model 1 ID", "gpt-4.1"),
            fill_textbox("Display name", "Support assistant"),
        ),
        height=1760,
    ),
    Shot(
        "console-register-vertex", "console", "/models?register=1", "light",
        "Register model endpoint",
        actions=(
            click_tab("Google Vertex AI"),
            fill_textbox("Google Cloud project ID", "fictional-vertex-project"),
            fill_textbox("Google service account",
                         "fictional@fictional-vertex-project.iam.gserviceaccount.com"),
            fill_textbox("Google identity provider",
                         "//iam.googleapis.com/projects/000000000000/locations/global/"
                         "workloadIdentityPools/fictional/providers/fictional"),
            fill_textbox("Microsoft Entra application ID URI",
                         "api://00000000-1111-2222-3333-444444444444"),
            verify_guided_workspace,
        ),
        height=1750,
    ),
    Shot(
        "console-register-vertex-mobile", "console", "/models?register=1", "dark",
        "Register model endpoint",
        actions=(click_tab("Google Vertex AI"), verify_guided_workspace), width=390, height=2350,
    ),
    Shot(
        "console-register-custom-chat", "console", "/models?register=1", "light",
        "Register model endpoint",
        actions=(
            click_tab("OpenAI compatible"),
            fill_textbox("Endpoint URL", "https://models.contoso.com/openai/v1"),
            fill_textbox("Key Vault secret URI",
                         "https://kv-contoso-ai.vault.azure.net/secrets/demo-custom-key"),
            fill_text("Model 1 ID", "fictional/Exact-Model"),
        ),
        height=1700,
    ),
    # Draft-saving reviews share the API. Keep this terminal block after all read-only shots.
    Shot(
        "console-vertex-review", "console", "/models", "light",
        "Publish a model", actions=(review_vertex_release,), height=2200,
    ),
    Shot(
        "console-vertex-review-mobile", "console", "/models", "dark",
        "Publish a model", actions=(review_vertex_release,), width=390, height=3400,
    ),
    Shot(
        "console-compatible-release", "console", "/models", "light", "Publish a model",
        actions=(review_compatible_release,), height=2300,
    ),
    Shot(
        "console-bedrock-release", "console", "/models", "light", "Publish a model",
        actions=(review_bedrock_release,), height=1700,
    ),
    Shot(
        "console-bedrock-release-mobile", "console", "/models", "dark", "Publish a model",
        actions=(review_bedrock_release,), width=390, height=1600,
    ),
    Shot(
        "console-anthropic-endpoint", "console", "/models?tab=endpoints", "dark",
        "Model endpoints", actions=(open_anthropic_endpoint,), height=2000,
    ),
    Shot(
        "console-bedrock-key", "console", "/models?tab=endpoints", "light",
        "Model endpoints", actions=(open_bedrock_key,), height=1300,
    ),
    # Register the fictional edge parent after the provider reviews.
    Shot(
        "console-self-hosted-publication-review", "console", "/models?tab=published", "light",
        "Published models", actions=(_review_fictional_edge,), height=2100,
    ),
    Shot(
        "console-self-hosted-publication-review-narrow",
        "console", "/models?tab=published", "light", "Published models",
        actions=(_review_fictional_edge,), width=430, height=3200,
    ),
    Shot(
        "console-self-hosted-mcp-review", "console", "/mcps?tab=published", "light",
        "Published MCP servers", actions=(_review_fictional_edge_mcp,), height=2300,
    ),
    # The same runtime once proof runs are recorded: qualifying, then open to a colleague.
    Shot(
        "console-self-hosted-qualifying", "console", "/models?tab=published", "light",
        "Published models",
        actions=(_review_self_hosted_stage(
            "qualifying", "Apply is allowed for your own grant only"
        ),),
        height=1500,
    ),
    Shot(
        "console-self-hosted-verified", "console", "/models?tab=published", "dark",
        "Published models",
        actions=(_review_self_hosted_stage("opening", "Every check is confirmed"),), height=1500,
    ),
    # A model server on the same network. The gateway's page, below, lists the approval.
    Shot(
        "console-register-self-hosted", "console", "/models?register=1", "light",
        "Register model endpoint", actions=(_register_private_server,), height=1300,
    ),
    Shot(
        "console-self-hosted-model-review", "console", "/models?tab=published", "light",
        "Published models", actions=(_review_private_server,), height=2100,
    ),
    # It reports its calls before MOSAIC counts them, so the setup shot comes first.
    Shot(
        "console-self-hosted-usage-setup", "console", "/gateways?tab=self-hosted", "light",
        "Self-hosted gateways",
        actions=(
            self_hosted_usage("reported"),
            select_option("Parent APIM service", "Field Lab APIM"),
            click_button(re.compile(r"plant-edge")),
            click_button("Set up usage reporting"),
            wait_for_text("Application Insights keeps every call it gets"),
        ),
        height=1100,
    ),
    Shot(
        "console-self-hosted-gateways", "console", "/gateways?tab=self-hosted", "light",
        "Self-hosted gateways",
        actions=(
            self_hosted_usage("counted"),
            select_option("Parent APIM service", "Field Lab APIM"),
            click_button(re.compile(r"plant-edge")),
            wait_for_text("Last call reported"),
            wait_for_text("Publications on this runtime"),
        ),
        height=1100,
    ),
    # These take everyone's access away and report the runtime as gone, so no other shot of it
    # follows them.
    Shot(
        "console-self-hosted-retire", "console", "/gateways?tab=self-hosted", "light",
        "Self-hosted gateways",
        actions=(
            self_hosted_usage("counted"), self_hosted_stage("closed"), retire_edge,
            wait_for_text("No call or proof run has been seen since then."),
        ),
        height=1100,
    ),
    Shot(
        "console-self-hosted-retire-wait", "console", "/gateways?tab=self-hosted", "light",
        "Self-hosted gateways",
        actions=(
            self_hosted_stage("closed"), retire_edge, click_button("Report as gone"),
            wait_for_text("Wait until"),
        ),
        height=1000,
    ),
    # These add a contact, two roles and a waiting request to Customer Insights, so they follow
    # every shot that shows that center or the pending count.
    Shot(
        "portal-managed-center",
        "portal",
        "/managed-cost-centers",
        "light",
        "Only this cost center is shown",
        actions=(
            open_contact_center("/managed-cost-centers/{center}"),
            wait_for_text("An administrator reviews it."),
            wait_for_text("Notification preferences"),
            wait_for_text("Spend by day"),
        ),
        height=1050,
        delegated_reviewer=True,
    ),
    Shot(
        "portal-managed-center-usage",
        "portal",
        "/managed-cost-centers",
        "light",
        "Only this cost center is shown",
        actions=(
            open_contact_center("/managed-cost-centers/{center}?tab=usage"),
            wait_for_text("What it is spent on"),
        ),
        height=1450,
        delegated_reviewer=True,
    ),
    Shot(
        "portal-managed-center-budgets",
        "portal",
        "/managed-cost-centers",
        "dark",
        "Only this cost center is shown",
        actions=(
            open_contact_center("/managed-cost-centers/{center}?tab=budgets"),
            wait_for_text("Where each person stands"),
        ),
        height=1450,
        delegated_reviewer=True,
    ),
    Shot(
        "portal-change-request",
        "portal",
        "/managed-cost-centers",
        "light",
        "Only this cost center is shown",
        actions=(
            open_contact_center("/managed-cost-centers/{center}/change"),
            draft_change_request,
            wait_for_text("You are asking for"),
        ),
        delegated_reviewer=True,
    ),
    Shot(
        "portal-change-requests",
        "portal",
        "/managed-cost-centers",
        "light",
        "Only this cost center is shown",
        actions=(
            open_contact_center("/managed-cost-centers/{center}?tab=changes"),
            wait_for_text("Approved and applied"),
        ),
        delegated_reviewer=True,
    ),
    Shot(
        "console-change-request-review",
        "console",
        "/entitlements?tab=requests",
        "light",
        "Requests",
        actions=(
            open_contact_center(
                "/entitlements?tab=requests&selected={change}"
                "&requestKind=costCenterChange&mode=review"
            ),
            wait_for_text("Approve a different amount"),
        ),
    ),
    Shot(
        "console-model-list-turn-on", "console", "/models?tab=endpoints", "light",
        "Model endpoints", actions=(confirm_model_list,), height=1000,
    ),
    Shot(
        "console-model-list", "console", "/models?tab=endpoints", "light",
        "Model endpoints", actions=(read_model_list,), height=1240,
    ),
    Shot(
        "console-bedrock-model-list-turn-on", "console", "/models?tab=endpoints", "light",
        "Model endpoints", actions=(confirm_aws_list,), height=1100,
    ),
    Shot(
        "console-bedrock-model-list", "console", "/models?tab=endpoints", "light",
        "Model endpoints", actions=(read_aws_list,), height=1500,
    ),
    # After every page that lists endpoints, prices or usage, because it adds to all three.
    Shot(
        "console-billing-comparison",
        "console",
        "/pricing?tab=billing",
        "light",
        "Billing runs",
        actions=(open_claude_month, scroll_to_text("figures beside MOSAIC", margin=150)),
        height=1950,
    ),
    # These publish two more models and send notices, so nearly every other shot comes first.
    Shot(
        "console-new-models-waiting",
        "console",
        "/entitlements?tab=newModels",
        "light",
        "New models that cost centers",
        actions=(
            open_new_models("/entitlements?tab=newModels"),
            click_button("Details of Mistral Large for Customer Support"),
            wait_for_text("The rule changed after this was proposed"),
        ),
        height=1390,
    ),
    Shot(
        "console-cost-center-new-models",
        "console",
        "/cost-centers",
        "light",
        "Cost centers",
        actions=(
            open_new_models("/cost-centers/{center}?tab=newModels"),
            wait_for_text("If the models you publish today were new"),
            wait_for_text("What would happen"),
        ),
        height=1350,
    ),
    Shot(
        "console-new-model-settings",
        "console",
        "/settings?tab=newModels",
        "light",
        "What rules may do",
        actions=(
            open_new_models("/settings?tab=newModels"),
            scroll_to_text("Hold new models for cost centers", margin=200),
        ),
        height=1200,
    ),
    # Keep the unapplied key-setting change last, after provider reviews and connection shots.
    Shot(
        "console-model-change-review",
        "console",
        "/entitlements?tab=settings",
        "light",
        "Published model",
        actions=(review_demo_changes,),
        height=2600,
    ),
]


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0


def _wait_until_ready(url: str, process: subprocess.Popen[bytes], name: str, log: Path) -> None:
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{name} exited early; see {log}\n{log.read_text(errors='replace')}")
        try:
            if httpx.get(url, timeout=2).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"{name} did not become ready at {url}; see {log}")


@contextlib.contextmanager
def _running(
    name: str, command: list[str], cwd: Path, ready_url: str, logs: Path
) -> Iterator[None]:
    log_path = logs / f"{name}.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(command, cwd=cwd, stdout=log, stderr=subprocess.STDOUT)
        try:
            _wait_until_ready(ready_url, process, name, log_path)
            yield
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def _vite(app_dir: Path, port: int, preview: bool = False) -> list[str]:
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("Node.js is required to serve the console and portal")
    vite = app_dir / "node_modules" / "vite" / "bin" / "vite.js"
    if not vite.exists():
        raise RuntimeError(f"Run `npm ci` in {app_dir.relative_to(REPO_ROOT)} first")
    if preview and not (app_dir / "dist" / "index.html").exists():
        raise RuntimeError(f"Run `npm run build` in {app_dir.relative_to(REPO_ROOT)} first")
    mode = ["preview"] if preview else []
    return [node, str(vite), *mode, "--port", str(port), "--strictPort", "--host", "127.0.0.1"]


def _console_access_vite(port: int) -> list[str]:
    command = _vite(REPO_ROOT / "apps" / "web", port)
    return [
        *command,
        "--config",
        str(REPO_ROOT / "scripts" / "screenshots" / "console-access" / "vite.config.mjs"),
    ]


def _ensure_chromium() -> None:
    """Install Playwright's Chromium build if it is missing; a no-op once it is present."""

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            browser.close()
        return
    except PlaywrightError as error:
        if "Executable doesn't exist" not in str(error):
            raise
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)


def _stale_images(output: Path) -> list[Path]:
    names = {f"{shot.name}.png" for shot in SHOTS}
    return sorted(path for path in output.glob("*.png") if path.name not in names)


def _config_script(
    api_port: int, *, portal_url: str | None = None, console_access: bool = False
) -> str:
    config = {
        "apiBaseUrl": f"http://127.0.0.1:{api_port}",
        "authMode": "entra" if console_access else "local",
        "entraTenantId": "organizations",
        "entraClientId": "local-development",
        "entraApiScope": "api://local-development/access_as_user",
    }
    if portal_url is not None:
        config["portalUrl"] = portal_url
    return f"window.__MOSAIC_CONFIG__ = {json.dumps(config)};"


def _config_route(script: str) -> Callable[[Route], None]:
    # Playwright passes Request to a second positional parameter, even when it has a default.
    return lambda route: route.fulfill(content_type="application/javascript", body=script)


def _blur(
    image: Image.Image, rects: list[dict[str, float]], padding: int = BLUR_PADDING
) -> Image.Image:
    """Pixelate then blur each region, so no glyph shape survives to be read back."""

    width, height = image.size
    for rect in rects:
        left = max(int(rect["x"]) - padding, 0)
        top = max(int(rect["y"]) - padding, 0)
        right = min(int(rect["x"] + rect["width"]) + padding, width)
        bottom = min(int(rect["y"] + rect["height"]) + padding, height)
        if right <= left or bottom <= top:
            continue
        region = image.crop((left, top, right, bottom))
        # Taller text needs coarser cells: at the size that hides body text, a large heading still
        # keeps its word shapes. No region is left more than three cells high.
        cell = max(8, (bottom - top) // 3)
        # Cells are twice as wide as they are high. A monospaced letter is about one cell high and
        # wide, so with square cells each letter keeps a column of its own and can be guessed.
        small = region.resize(
            (max((right - left) // (cell * 2), 1), max((bottom - top) // cell, 1)),
            Image.Resampling.BILINEAR,
        )
        smeared = small.resize(region.size, Image.Resampling.BILINEAR)
        image.paste(smeared.filter(ImageFilter.GaussianBlur(max(3, cell // 3))), (left, top))
    return image


SPINNERS_GONE = """
() => ![...document.querySelectorAll('.fui-Spinner')].some(
  (element) => element.getClientRects().length > 0
)
"""


def _settle(page: Page) -> None:
    page.wait_for_load_state("networkidle")
    with contextlib.suppress(PlaywrightTimeoutError):
        page.wait_for_function(SPINNERS_GONE, timeout=15_000)
    page.wait_for_timeout(400)


def _assert_no_document_overflow(
    page: Page, context: str, *, expected_width: int | None = None
) -> None:
    geometry = page.evaluate(
        """() => {
          const root = document.documentElement
          const width = root.clientWidth
          const scrollX = window.scrollX
          if (root.scrollWidth <= width + 1 && scrollX === 0) {
            return {clientWidth: width, scrollWidth: root.scrollWidth, scrollX, offenders: []}
          }
          const offenders = [...document.querySelectorAll('body *')].flatMap(element => {
            if (!element.getClientRects().length) return []
            const rect = element.getBoundingClientRect()
            if (rect.right + scrollX <= width + 1 && rect.left + scrollX >= -1) return []
            return [{
              element: element.tagName.toLowerCase() + '.' + [...element.classList].join('.'),
              left: Math.round(rect.left + scrollX),
              right: Math.round(rect.right + scrollX),
            }]
          }).slice(0, 8)
          return {clientWidth: width, scrollWidth: root.scrollWidth, scrollX, offenders}
        }"""
    )
    if (
        geometry["scrollWidth"] > geometry["clientWidth"] + 1
        or geometry["scrollX"] != 0
        or (
            expected_width is not None
            and (
                geometry["clientWidth"] != expected_width
                or geometry["scrollWidth"] != expected_width
            )
        )
    ):
        raise CaptureError(f"{context}: document overflows horizontally: {json.dumps(geometry)}")


def _check_local_table_scroll(page: Page, context: str, *, require_scroll: bool = False) -> None:
    checked = 0
    for container in page.locator(".table-scroll").all():
        if not container.is_visible() or not container.evaluate(
            "(element) => element.scrollWidth > element.clientWidth + 1"
        ):
            continue
        for operation in ("direct scrolling", "scrollIntoView"):
            container.evaluate(
                """(element, operation) => {
                  element.scrollLeft = 0
                  if (operation === 'direct scrolling') element.scrollLeft = element.scrollWidth
                  else element.querySelector('table tr:last-child > :last-child')
                    .scrollIntoView({block: 'nearest', inline: 'end'})
                }""",
                operation,
            )
            _settle(page)
            if container.evaluate("(element) => element.scrollLeft") <= 0:
                raise CaptureError(
                    f"{context}: local table {operation} did not reveal its last column"
                )
            _assert_no_document_overflow(page, f"{context}: table {operation}", expected_width=1440)
        container.evaluate("(element) => { element.scrollLeft = 0 }")
        _assert_no_document_overflow(page, f"{context}: table reset", expected_width=1440)
        checked += 1
    if require_scroll and checked == 0:
        raise CaptureError(f"{context}: expected a locally scrollable table")
    print(f"verified {context}: document width 1440px; {checked} local tables and scrollIntoView")


def _capture_one(
    page: Page, shot: Shot, url: str, literals: list[str], output: Path, logs: Path
) -> Path:
    problems: list[str] = []
    page.on(
        "console",
        lambda message: (
            problems.append(f"console {message.type}: {message.text}")
            if message.type in {"error", "warning"}
            else None
        ),
    )
    page.on("pageerror", lambda error: problems.append(f"page error: {error}"))
    page.on(
        "response",
        lambda response: (
            problems.append(f"HTTP {response.status} {response.url}")
            if response.status >= 400
            else None
        ),
    )
    page.on("requestfailed", lambda request: problems.append(f"request failed: {request.url}"))
    try:
        page.goto(url + shot.path)
        _settle(page)
        _visible_text(page, shot.ready).wait_for(timeout=30_000)
        for action in shot.actions:
            action(page)
            _settle(page)
        page.mouse.move(0, 0)
        _settle(page)
        if shot.app == "console":
            _assert_no_document_overflow(page, shot.name, expected_width=shot.width)
    except Exception as error:
        # Debug artefacts stay in the capture log directory and are never redacted, so they
        # must not be copied into the repository.
        debug = logs / f"{shot.name}.failed.png"
        with contextlib.suppress(Exception):
            page.screenshot(path=debug, full_page=True)
        details = "\n".join(problems[-20:]) or "no browser errors were reported"
        raise CaptureError(f"{shot.name}: {error}\nPage at failure: {debug}\n{details}") from error
    rects: list[dict[str, float]] = page.evaluate(
        FIND_SENSITIVE_TEXT,
        {"literals": literals, "patterns": REDACTION_PATTERNS, "padding": BLUR_PADDING},
    )
    png = page.screenshot(animations="disabled", caret="hide")
    image = _blur(Image.open(io.BytesIO(png)).convert("RGB"), rects)
    target = output / f"{shot.name}.png"
    staged = output / f".{shot.name}.capture.png"
    try:
        image.save(staged, optimize=True)
        staged.replace(target)
    finally:
        staged.unlink(missing_ok=True)
    shown = target.resolve()
    if shown.is_relative_to(REPO_ROOT):
        shown = shown.relative_to(REPO_ROOT)
    print(f"captured {shown} ({len(rects)} regions blurred)")
    return target


# The built-in palettes' solid panel color, which dialogs, drawers, and every fallback use.
SOLID_PANEL: dict[Theme, str] = {"light": "rgb(255, 255, 255)", "dark": "rgb(27, 34, 51)"}

# Reads an element's paint, the bar drawn in its ::before, and what the shell's tokens resolve to.
SHELL_PAINT = """element => {
  const resolve = token => {
    const probe = document.createElement('span');
    probe.style.backgroundColor = `var(${token})`;
    element.append(probe);
    const color = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return color;
  };
  const style = getComputedStyle(element);
  return {
    blur: style.backdropFilter, background: style.backgroundColor, radius: style.borderRadius,
    padding: style.padding, bar: getComputedStyle(element, '::before').backgroundColor,
    glass: resolve('--mosaic-glass'), surface: resolve('--mosaic-surface'),
    solid: resolve('--mosaic-surface-solid'), rail: resolve('--mosaic-rail'),
    page: resolve('--mosaic-bg'),
  };
}"""


def _translucent(color: str) -> bool:
    channels = re.findall(r"[\d.]+", color)
    return len(channels) == 4 and 0 < float(channels[3]) < 1


def _check_portal_appearance(page: Page, theme: Theme) -> None:
    origin = "/".join(page.url.split("/")[:3])
    expected = SOLID_PANEL[theme]
    session = page.context.new_cdp_session(page)
    try:
        page.goto(origin + "/cost-centers?view=discover")
        _settle(page)
        join_link = page.get_by_role("link", name="Request to join", exact=True).first
        join_route = join_link.get_attribute("href")
        if not join_route:
            raise CaptureError("portal: the fictional published center has no join route")
        routes = (
            ("/usage", ".usage-kpi-card"),
            ("/catalog", ".resource-list"),
            ("/access", ".resource-list"),
            ("/requests", ".request-card"),
            ("/cost-centers", ".cost-center-list"),
            ("/cost-centers?view=discover", ".cost-center-list"),
            ("/cost-centers/new", ".request-form-section"),
            (join_route, ".request-form-section"),
        )
        for width, height in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            for route, surface in routes:
                page.goto(origin + route)
                _settle(page)
                page.locator(surface).first.wait_for()
                if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
                    raise CaptureError(f"portal: {route} overflows at {width}px in {theme}")
                if route == "/cost-centers?view=discover":
                    contrast = page.get_by_role(
                        "link", name="Request to join", exact=True
                    ).first.evaluate(
                        """element => {
                          const luminance = color => {
                            const [r, g, b] = color.match(/[\\d.]+/g).slice(0, 3).map(value => {
                              const channel = Number(value) / 255;
                              return channel <= 0.04045 ? channel / 12.92
                                : ((channel + 0.055) / 1.055) ** 2.4;
                            });
                            return 0.2126 * r + 0.7152 * g + 0.0722 * b;
                          };
                          const style = getComputedStyle(element);
                          const text = luminance(style.color);
                          const background = luminance(style.backgroundColor);
                          return (Math.max(text, background) + 0.05)
                            / (Math.min(text, background) + 0.05);
                        }"""
                    )
                    if contrast < 4.5:
                        raise CaptureError(
                            f"portal: join action contrast {contrast:.2f} is below 4.5 in {theme}"
                        )
                # The top bar is a band that blurs what scrolls beneath it, with the glass bar
                # drawn inside it. The rail is a solid color of its own.
                topbar = page.locator(".topbar").evaluate(SHELL_PAINT)
                if (
                    topbar["blur"] != "blur(20px) saturate(1.4)"
                    or topbar["bar"] != topbar["glass"]
                    or not _translucent(topbar["glass"])
                ):
                    raise CaptureError(
                        f"portal: {route} top bar does not use {theme} glass chrome: {topbar}"
                    )
                rail = page.locator(".sidebar").evaluate(SHELL_PAINT)
                if rail["blur"] != "none" or rail["background"] != rail["rail"]:
                    raise CaptureError(
                        f"portal: {route} rail is not the solid {theme} rail: {rail}"
                    )
                panel = page.locator(surface).first.evaluate(SHELL_PAINT)
                if panel["background"] != panel["surface"] or not _translucent(panel["surface"]):
                    raise CaptureError(
                        f"portal: {route} {surface} is not a {theme} glass panel: {panel}"
                    )
                if panel["solid"] != expected:
                    raise CaptureError(
                        f"portal: {route} does not use the built-in {theme} panel color: {panel}"
                    )
                if panel["radius"] != "20px":
                    raise CaptureError(f"portal: {route} does not use rounded panels")
                if surface in (".usage-kpi-card", ".request-card") and panel["padding"] != "20px":
                    raise CaptureError(
                        f"portal: {route} Fluent card styles override panel spacing"
                    )
                # Fluent paints menus, dialogs, and drawers from its provider, which stays solid.
                provider = page.locator(".fui-FluentProvider").first.evaluate(SHELL_PAINT)
                if provider["background"] != expected:
                    raise CaptureError(f"portal: {route} Fluent surfaces are not solid in {theme}")
            page.goto(origin + "/catalog")
            _settle(page)
            page.get_by_role("button", name=re.compile("^View access options for ")).first.click()
            drawer = page.get_by_role("dialog")
            drawer.wait_for()
            background = drawer.evaluate("element => getComputedStyle(element).backgroundColor")
            if background != expected:
                raise CaptureError(f"portal: {theme} detail drawer is not opaque")
            page.keyboard.press("Escape")
            drawer.wait_for(state="hidden")

        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(origin + "/usage")
        _settle(page)

        def solid_everywhere(reason: str) -> None:
            topbar = page.locator(".topbar").evaluate(SHELL_PAINT)
            if topbar["blur"] != "none":
                raise CaptureError(f"portal: {reason} did not disable the top bar's blur")
            if topbar["background"] != topbar["page"] or topbar["bar"] != expected:
                raise CaptureError(f"portal: {reason} left the top bar translucent: {topbar}")
            rail = page.locator(".sidebar").evaluate(SHELL_PAINT)
            if rail["blur"] != "none" or _translucent(rail["background"]):
                raise CaptureError(f"portal: {reason} left the rail translucent: {rail}")
            for selector in (".content", ".usage-kpi-card"):
                panel = page.locator(selector).first.evaluate(SHELL_PAINT)
                if panel["background"] != expected:
                    raise CaptureError(f"portal: {reason} left {selector} translucent: {panel}")

        for feature, value in (
            ("prefers-reduced-transparency", "reduce"),
            ("prefers-contrast", "more"),
            ("forced-colors", "active"),
        ):
            session.send(
                "Emulation.setEmulatedMedia",
                {"features": [{"name": feature, "value": value}]},
            )
            if feature != "forced-colors":
                solid_everywhere(feature)
            else:
                # Forced colors replace every background, so only the blur is ours to check.
                for selector in (".sidebar", ".topbar"):
                    if page.locator(selector).evaluate(SHELL_PAINT)["blur"] != "none":
                        raise CaptureError(f"portal: {feature} did not disable {selector} blur")
            session.send("Emulation.setEmulatedMedia", {"features": []})

        # Stand in for a browser without blur: drop the rules that need it, and apply the ones that
        # are only for its absence.
        page.evaluate(
            """() => {
              for (const sheet of document.styleSheets) {
                for (let index = sheet.cssRules.length - 1; index >= 0; index--) {
                  const rule = sheet.cssRules[index];
                  if (rule instanceof CSSSupportsRule &&
                      rule.conditionText.includes('backdrop-filter')) {
                    const absent = rule.conditionText.trim().startsWith('not')
                      ? [...rule.cssRules].map(inner => inner.cssText) : [];
                    sheet.deleteRule(index);
                    for (const text of absent.reverse()) sheet.insertRule(text, index);
                  }
                }
              }
            }"""
        )
        solid_everywhere("unsupported blur")
    finally:
        session.send("Emulation.setEmulatedMedia", {"features": []})
        session.detach()
    print(f"verified portal {theme} glass, solid fallbacks, mobile reflow, and blur fallbacks")


def _check_navigation(page: Page, app: App) -> None:
    """Exercise shell geometry and focus using the same fictional estate as the captures."""
    origin = "/".join(page.url.split("/")[:3])
    original_preference = page.evaluate("localStorage.getItem('mosaic-theme')")
    # The rail starts compact. These checks exercise both states from the expanded one, so expand
    # it the way a person's stored choice would.
    rail_key = "mosaic.portal.primary.collapsed" if app == "portal" else "mosaic.primary.collapsed"
    page.evaluate("key => localStorage.setItem(key, 'false')", rail_key)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(origin + ("/catalog" if app == "portal" else "/dashboard"))
    _settle(page)
    content_before = page.locator(".content-inner").bounding_box()
    page.get_by_role("button", name="Collapse navigation", exact=True).click()
    sidebar = page.locator(".sidebar")
    collapsed = sidebar.bounding_box()
    if collapsed is None or collapsed["width"] > 90:
        raise CaptureError(f"{app}: collapsed primary navigation is not a compact rail")
    content_after = page.locator(".content-inner").bounding_box()
    if (
        content_before is None
        or content_after is None
        or (content_after["width"] - content_before["width"] < 120)
    ):
        raise CaptureError(f"{app}: collapsing primary navigation did not release its width")
    if app == "portal":
        appearance = page.get_by_role("button", name=re.compile("^Appearance: "))
        appearance.click()
        page.get_by_role("menuitem", name=re.compile(r"^Dark(?: \(selected\))?$")).click()
        if page.locator("html").get_attribute("data-theme") != "dark":
            raise CaptureError("portal: compact appearance control did not select dark")
    page.get_by_role("button", name="Expand navigation", exact=True).click()
    expanded = sidebar.bounding_box()
    if expanded is None or expanded["width"] < 200:
        raise CaptureError(f"{app}: expanding primary navigation did not restore its labels")

    if app == "portal":
        appearance = page.get_by_role("group", name="Appearance")
        for preference in ("Light", "Dark", "System"):
            appearance.get_by_role("button", name=preference, exact=True).click()
            if page.evaluate("localStorage.getItem('mosaic-theme')") != preference.lower():
                raise CaptureError(f"portal: appearance did not persist {preference}")
        page.goto(origin + "/usage")
        _settle(page)
        section_navigation = page.get_by_role("navigation", name="Usage sections")
        section_content = section_navigation.locator("..").locator("> div").last
        before = section_content.bounding_box()
        page.get_by_role("button", name="Collapse Usage sections", exact=True).click()
        after = section_content.bounding_box()
        if before is None or after is None or after["width"] - before["width"] < 150:
            raise CaptureError("portal: collapsing usage sections did not release its width")
        page.get_by_role("button", name="Expand Usage sections", exact=True).click()
        if original_preference:
            page.evaluate(
                "preference => localStorage.setItem('mosaic-theme', preference)",
                original_preference,
            )
        page.goto(origin + "/")
        page.wait_for_url(origin + "/usage")
        page.goto(origin + "/access")
        _settle(page)
        rows = page.locator(".access-list")
        before = rows.bounding_box()
        grant_opener = page.get_by_role("button", name=re.compile("^View access for ")).first
        grant_opener.click()
        dialog = page.get_by_role("dialog")
        dialog.wait_for()
        after = rows.bounding_box()
        if (
            before is None
            or after is None
            or any(abs(before[axis] - after[axis]) > 1 for axis in ("x", "y", "width", "height"))
        ):
            raise CaptureError("portal: opening grant details moved the access list")
        if not dialog.evaluate("(element) => element.contains(document.activeElement)"):
            raise CaptureError("portal: opening grant details did not move focus inside")
        page.keyboard.press("Escape")
        dialog.wait_for(state="hidden")
        page.wait_for_function(
            "(element) => element === document.activeElement", arg=grant_opener.element_handle()
        )
        if rows.bounding_box() != before:
            raise CaptureError("portal: closing grant details changed the access list")
        open_grant_connection("gpt-4o", "Customer Insights")(page)
        page.get_by_role("button", name="Show primary key", exact=True).click()
        page.locator("[data-secret]").wait_for()
        select = page.get_by_role("combobox", name="Grant", exact=True)
        selected_grant = select.input_value()
        general = next(
            text.strip()
            for text in select.locator("option").all_inner_texts()
            if text.startswith("General ·")
        )
        select.select_option(label=general)
        _settle(page)
        if (
            page.locator("[data-secret]").count()
            or page.get_by_role("button", name="Connection details", exact=True).get_attribute(
                "aria-expanded"
            )
            != "false"
        ):
            raise CaptureError("portal: switching grants retained connection details or a key")
        select.select_option(value=selected_grant)
        page.get_by_role("button", name="Connection details", exact=True).click()
        page.get_by_role("button", name="Show primary key", exact=True).click()
        page.locator("[data-secret]").wait_for()
        page.get_by_role("button", name="Close details", exact=True).click()
        page.get_by_role("dialog").wait_for(state="hidden")
        if page.locator("[data-secret]").count():
            raise CaptureError("portal: closing grant details retained a key")
        page.get_by_role("button", name="View access for gpt-4o", exact=True).click()
        _settle(page)
        if page.get_by_role("combobox", name="Grant", exact=True).input_value() != "":
            raise CaptureError("portal: reopening grant details retained the previous selection")
        page.keyboard.press("Escape")
        page.get_by_role("dialog").wait_for(state="hidden")
        page.goto(origin + "/usage?tab=resources")
        page.get_by_role("table", name="Usage by resource", exact=True).wait_for()
        if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
            raise CaptureError("portal: resource usage overflows the desktop viewport horizontally")
    else:
        _check_console_reflow(page)
        search = page.get_by_role("textbox", name="Search MOSAIC pages", exact=True)
        search.fill("model endpoints")
        page.get_by_role("link", name="Models · Model endpoints", exact=True).click()
        page.get_by_role("heading", name="Model endpoints", exact=True).wait_for()

    page.set_viewport_size({"width": 390, "height": 844})
    opener = page.get_by_role("button", name="Open navigation", exact=True)
    opener.click()
    dialog = page.get_by_role("dialog", name="Navigation", exact=True)
    dialog.wait_for()
    if not dialog.evaluate("(element) => element.contains(document.activeElement)"):
        raise CaptureError(f"{app}: opening mobile navigation did not move focus inside")
    if not page.locator("main").evaluate("(element) => element.inert"):
        raise CaptureError(f"{app}: mobile navigation did not make the background inert")
    page.keyboard.press("Escape")
    if not opener.evaluate("(element) => element === document.activeElement"):
        raise CaptureError(f"{app}: closing mobile navigation did not restore focus")
    if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
        raise CaptureError(f"{app}: the mobile shell overflows the viewport horizontally")
    if app == "console":
        _check_identity_workspace(page)
    elif app == "portal":
        page.goto(origin + "/catalog")
        _settle(page)
        page.get_by_role("button", name=re.compile("^View access options for ")).first.click()
        dialog = page.get_by_role("dialog")
        dialog.wait_for()
        box = dialog.bounding_box()
        if box is None or box["x"] < -1 or box["width"] > 391:
            raise CaptureError("portal: mobile access options do not fit the viewport")
        if dialog.evaluate("(element) => element.scrollWidth > element.clientWidth + 1"):
            raise CaptureError("portal: mobile access options overflow horizontally")
        page.keyboard.press("Escape")
        dialog.wait_for(state="hidden")
    print(f"verified {app} desktop collapse, mobile navigation, and contextual layout")


def _check_identity_workspace(page: Page) -> None:
    origin = "/".join(page.url.split("/")[:3])
    page.goto(origin + "/identity?tab=users")
    _settle(page)
    row = page.get_by_role("button", name=re.compile(r"^Megan Bowen"))
    row.wait_for()
    if page.get_by_role("dialog").count():
        raise CaptureError("console: identity details opened without a selection")
    row.click()
    page.get_by_role("button", name="Edit local metadata", exact=True).wait_for()
    if page.get_by_role("dialog").count():
        raise CaptureError("console: selecting identity details opened a modal")
    if page.get_by_role("textbox", name="Local label", exact=True).count():
        raise CaptureError("console: identity overview immediately exposes an editor")
    page.get_by_role("button", name="Edit local metadata", exact=True).click()
    editor = page.get_by_role("region", name="Edit Megan Bowen", exact=True)
    editor.wait_for()
    label = editor.get_by_role("textbox", name="Local label", exact=True)
    heading = editor.get_by_role("heading", name="Edit Megan Bowen", level=2, exact=True)
    page.wait_for_function(
        "(element) => element === document.activeElement", arg=heading.element_handle()
    )
    label.fill("Megan Bowen review draft")
    page.locator("[data-workspace-editor]").get_by_role("button", name="Back", exact=True).click()
    page.get_by_role("dialog", name="Discard unsaved changes?", exact=True).wait_for()
    page.get_by_role("button", name="Stay", exact=True).click()
    page.get_by_role("dialog", name="Discard unsaved changes?", exact=True).wait_for(state="hidden")
    page.wait_for_function(
        "(element) => element === document.activeElement", arg=label.element_handle()
    )
    if label.input_value() != "Megan Bowen review draft":
        raise CaptureError("console: keeping identity edits lost the draft")
    editor.get_by_role("button", name="Cancel", exact=True).click()
    page.get_by_role("dialog", name="Discard unsaved changes?", exact=True).wait_for()
    page.get_by_role("button", name="Discard changes", exact=True).click()
    overview_action = page.get_by_role("button", name="Edit local metadata", exact=True)
    editor.wait_for(state="hidden")
    page.wait_for_function(
        "(element) => element === document.activeElement", arg=overview_action.element_handle()
    )
    page.get_by_role("button", name="Back to list", exact=True).click()
    page.wait_for_function(
        "(element) => element === document.activeElement", arg=row.element_handle()
    )
    if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
        raise CaptureError("console: mobile identity workspace overflows the viewport")

    page.get_by_role("button", name="Add person", exact=True).click()
    add = page.get_by_role("region", name="Add person", exact=True)
    add.wait_for()
    add.get_by_role("textbox", name="Directory search", exact=True).fill("hen")
    add.get_by_role("button", name="Select Henrietta Mueller", exact=True).click()
    add.get_by_role("button", name="Add Henrietta Mueller", exact=True).wait_for()
    add.locator(".identity-avatar-user img").first.wait_for()
    if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
        raise CaptureError("console: mobile directory picker overflows the viewport")
    add.get_by_role("button", name="Cancel", exact=True).click()
    confirmation = page.get_by_role("dialog", name="Discard unsaved changes?", exact=True)
    confirmation.wait_for()
    confirmation.get_by_role("button", name="Discard changes", exact=True).click()
    add.wait_for(state="hidden")

    for width in (768, 1440):
        page.set_viewport_size({"width": width, "height": 900})
        if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
            raise CaptureError(f"console: identity workspace overflows at {width}px")
    identity_nav = page.get_by_role("navigation", name="Identity sections", exact=True)
    nav_box = identity_nav.bounding_box()
    content_box = identity_nav.locator("..").locator("> div").last.bounding_box()
    if nav_box is None or content_box is None or nav_box["x"] + nav_box["width"] > content_box["x"]:
        raise CaptureError("console: identity section navigation overlaps section content")
    for button in identity_nav.get_by_role("button").all():
        button_box = button.bounding_box()
        if (
            button_box is None
            or button_box["x"] < nav_box["x"] - 1
            or button_box["x"] + button_box["width"] > nav_box["x"] + nav_box["width"] + 1
        ):
            raise CaptureError("console: identity section button overflows navigation container")

    def _without_group_claims(route: Route) -> None:
        response = route.fetch()
        payload = response.json()
        payload["groupClaimsEnabled"] = False
        route.fulfill(response=response, json=payload)

    page.route("**/api/v1/directory/status", _without_group_claims)
    try:
        page.goto(origin + "/identity?tab=users")
        _settle(page)
        page.get_by_text("Security-group grants are not enforceable yet", exact=True).wait_for()
        for width in (1440, 768):
            page.set_viewport_size({"width": width, "height": 900})
            _assert_no_document_overflow(
                page, f"console: identity group-claims warning at {width}px", expected_width=width
            )
    finally:
        page.unroute("**/api/v1/directory/status", _without_group_claims)

    for section, name, edit, field_label in (
        ("users", "Megan Bowen", "Edit local metadata", "Local label"),
        ("groups", "Data Science", "Edit group", "Description"),
    ):
        page.goto(origin + f"/identity?tab={section}")
        _settle(page)
        page.get_by_role("button", name=re.compile(r"^" + re.escape(name))).click()
        page.get_by_role("button", name=edit, exact=True).click()
        draft = page.get_by_role("textbox", name=field_label, exact=True)
        draft.fill(f"{name} section draft")
        page.set_viewport_size({"width": 768, "height": 900})
        page.get_by_label("Identity section", exact=True).select_option("agents")
        page.get_by_role("dialog", name="Discard unsaved changes?", exact=True).wait_for()
        page.get_by_role("button", name="Stay", exact=True).click()
        page.get_by_role("dialog", name="Discard unsaved changes?", exact=True).wait_for(
            state="hidden"
        )
        page.wait_for_function(
            "(element) => element === document.activeElement", arg=draft.element_handle()
        )
        if f"tab={section}" not in page.url or draft.input_value() != f"{name} section draft":
            raise CaptureError("console: cancelling a section change lost the section or draft")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.get_by_role("navigation", name="Identity sections", exact=True).get_by_role(
            "button", name="Agents", exact=True
        ).click()
        page.get_by_role("dialog", name="Discard unsaved changes?", exact=True).wait_for()
        page.get_by_role("button", name="Discard changes", exact=True).click()
        # A function, not a bare expression: the apps' Content-Security-Policy forbids the eval a
        # bare expression needs.
        page.wait_for_function(
            "() => new URLSearchParams(location.search).get('tab') === 'agents'"
        )
        page.locator("[data-workspace-editor]").wait_for(state="hidden")
        if page.get_by_role("dialog", name="Discard unsaved changes?", exact=True).count():
            raise CaptureError("console: discarding a section draft left the confirmation open")

    page.emulate_media(forced_colors="active")
    glass = page.locator(".sidebar").evaluate(
        "(element) => getComputedStyle(element).backdropFilter"
    )
    if glass != "none":
        raise CaptureError("console: forced colors did not disable translucent navigation")
    page.emulate_media(forced_colors="none")
    print(
        "verified identity focus, dirty drafts, section navigation, picker selection, "
        "reflow, and forced colors"
    )


def _check_console_reflow(page: Page) -> None:
    origin = "/".join(page.url.split("/")[:3])
    page.goto(origin + "/analytics")
    _settle(page)
    content_width = "() => document.querySelector('nav[aria-label=\"Analytics sections\"]').parentElement.lastElementChild.getBoundingClientRect().width"
    wrapped_controls = """() => [...document.querySelectorAll('.fui-Button, .fui-Badge')]
      .filter(element => element.getClientRects().length && !element.closest('[aria-pressed]')
        && !element.querySelector('time') && !element.getAttribute('aria-label')?.startsWith('Select '))
      .flatMap(element => {
        const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT)
        const failures = []
        while (walker.nextNode()) {
          const text = walker.currentNode
          if (!text.textContent.trim()) continue
          const range = document.createRange()
          range.selectNodeContents(text)
          const tops = [...range.getClientRects()].filter(r => r.width > 0 && r.height > 0)
            .map(r => Math.round(r.top))
          if (new Set(tops).size > 1) failures.push(text.textContent.trim())
        }
        return failures
      })"""
    for theme in ("light", "dark"):
        page.set_viewport_size({"width": 1440, "height": 900})
        page.reload()
        _settle(page)
        page.get_by_role("group", name="Appearance", exact=True).get_by_role(
            "button", name=theme.capitalize(), exact=True
        ).click()
        page.wait_for_function(
            "(theme) => document.documentElement.dataset.theme === theme", arg=theme
        )
        nav = page.get_by_role("navigation", name="Analytics sections", exact=True)
        expanded = page.evaluate(content_width)
        secondary_expanded = nav.bounding_box()
        primary_expanded = page.locator(".sidebar").bounding_box()
        page.get_by_role("button", name="Collapse Analytics sections", exact=True).click()
        collapsed = page.evaluate(content_width)
        secondary_collapsed = nav.bounding_box()
        if (
            secondary_expanded is None
            or secondary_collapsed is None
            or (
                collapsed - expanded < 150
                or abs(
                    collapsed
                    - expanded
                    - (secondary_expanded["width"] - secondary_collapsed["width"])
                )
                > 1
            )
        ):
            raise CaptureError(
                f"console: {theme} secondary collapse did not release its full width"
            )
        for item in nav.get_by_role("button").all()[1:]:
            if not item.locator("svg").count() or not item.get_attribute("aria-label"):
                raise CaptureError(
                    "console: collapsed section is missing an icon or accessible label"
                )
        page.get_by_role("button", name="Collapse navigation", exact=True).click()
        both = page.evaluate(content_width)
        primary_collapsed = page.locator(".sidebar").bounding_box()
        if (
            primary_expanded is None
            or primary_collapsed is None
            or (
                both - collapsed < 120
                or abs(both - collapsed - (primary_expanded["width"] - primary_collapsed["width"]))
                > 1
            )
        ):
            raise CaptureError(f"console: {theme} primary collapse did not release its full width")
        page.get_by_role("button", name="Expand Analytics sections", exact=True).click()
        primary_only = page.evaluate(content_width)
        if both - primary_only < 150 or abs(both - primary_only - (collapsed - expanded)) > 1:
            raise CaptureError(f"console: {theme} secondary expansion did not restore its width")
        page.get_by_role("button", name="Expand navigation", exact=True).click()
        if abs(page.evaluate(content_width) - expanded) > 1:
            raise CaptureError(
                f"console: {theme} both expanded rails did not restore the workspace"
            )
        for width in (1920, 1440, 1280, 768, 720, 390):
            page.set_viewport_size({"width": width, "height": 900})
            if page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"):
                raise CaptureError(f"console: {theme} workspace overflows at {width}px")
            if failures := page.evaluate(wrapped_controls):
                raise CaptureError(f"console: wrapped controls at {width}px: {failures}")
    page.set_viewport_size({"width": 1440, "height": 900})
    for theme in ("light", "dark"):
        page.goto(origin + "/pools")
        _settle(page)
        page.get_by_role("group", name="Appearance", exact=True).get_by_role(
            "button", name=theme.capitalize(), exact=True
        ).click()
        page.wait_for_function(
            "(theme) => document.documentElement.dataset.theme === theme", arg=theme
        )
        primary = page.locator(".sidebar").bounding_box()
        secondary = page.get_by_role("navigation", name="Pools sections", exact=True).bounding_box()
        if (
            primary is None
            or primary["width"] < 200
            or (secondary is None or secondary["width"] < 200)
        ):
            raise CaptureError(f"console: {theme} pool checks require both expanded rails")
        page.get_by_role("list", name="Model pools", exact=True).get_by_role(
            "button", name=re.compile(r"^Anthropic Claude")
        ).click()
        sections = page.get_by_role("navigation", name="Pool sections", exact=True)
        for section in (
            "Overview",
            "Models and deployments",
            "Access and connection",
            "Health",
            "Policy and runs",
        ):
            sections.get_by_role("button", name=section, exact=True).click()
            _settle(page)
            if section == "Health":
                wait_for_text("Breaker tripped")(page)
                scroll_to_text("calls to each model ended", margin=168)(page)
                _settle(page)
            _assert_no_document_overflow(
                page,
                f"console: {theme} pool {section} with both rails expanded",
                expected_width=1440,
            )
            _check_local_table_scroll(page, f"{theme} pool {section}")
        page.goto(origin + "/pricing")
        _settle(page)
        page.get_by_role("group", name="Appearance", exact=True).get_by_role(
            "button", name=theme.capitalize(), exact=True
        ).click()
        page.wait_for_function(
            "(theme) => document.documentElement.dataset.theme === theme", arg=theme
        )
        page.get_by_role("table", name="Prices", exact=True).wait_for()
        primary = page.locator(".sidebar").bounding_box()
        secondary = page.get_by_role(
            "navigation", name="Pricing sections", exact=True
        ).bounding_box()
        if (
            primary is None
            or primary["width"] < 200
            or (secondary is None or secondary["width"] < 200)
        ):
            raise CaptureError(f"console: {theme} pricing checks require both expanded rails")
        _assert_no_document_overflow(page, f"{theme} pricing", expected_width=1440)
        _check_local_table_scroll(page, f"{theme} pricing", require_scroll=True)
        fill_text("Find a model", "2024-11-20")(page)
        wait_for_text("Changes ")(page)
        _settle(page)
        _assert_no_document_overflow(page, f"{theme} filtered pricing", expected_width=1440)
        _check_local_table_scroll(page, f"{theme} filtered pricing", require_scroll=True)
        page.goto(origin + "/analytics")
        _settle(page)
    print(
        "verified every pool section, scrolled Health, and Pricing with both expanded rails in both themes"
    )
    print("verified both themes, all rail combinations, width recovery, reflow, and control lines")


def _check_console_handoff(page: Page, shot: Shot, api_port: int, portal_url: str) -> None:
    link = page.get_by_role("link", name="Open end-user portal", exact=True)
    if link.get_attribute("href") != portal_url or link.get_attribute("target") is not None:
        raise CaptureError(f"{shot.name}: expected an explicit same-tab portal link")
    if (
        page.get_by_role("navigation").count()
        or page.get_by_text("Unexpected administrator content", exact=True).count()
    ):
        raise CaptureError(f"{shot.name}: the User-only fixture exposed administrator content")
    page.keyboard.press("Tab")
    if not link.evaluate("(element) => element === document.activeElement"):
        raise CaptureError(f"{shot.name}: the portal link is not first in keyboard order")
    page.keyboard.press("Tab")
    sign_out = page.get_by_role("button", name="Sign out", exact=True)
    if not sign_out.evaluate("(element) => element === document.activeElement"):
        raise CaptureError(f"{shot.name}: Sign out is not keyboard reachable after the portal")
    for width in sorted({shot.width, 390, 320}, reverse=True):
        page.set_viewport_size({"width": width, "height": 900})
        _assert_no_document_overflow(page, f"{shot.name} at {width}px", expected_width=width)
        layout = page.evaluate(
            """() => {
              const rect = selector => document.querySelector(selector).getBoundingClientRect()
              const explanation = rect('.portal-handoff-explanation')
              const destination = rect('.portal-handoff-destination')
              const account = rect('.portal-handoff-account')
              const link = document.querySelector('.portal-handoff-panel a')
              return {
                columns: destination.left >= explanation.right,
                stacked: destination.top >= explanation.bottom && account.top >= destination.bottom,
                actionFits: link.scrollWidth <= link.clientWidth,
              }
            }"""
        )
        if not layout["actionFits"] or not layout["columns" if width > 720 else "stacked"]:
            raise CaptureError(
                f"{shot.name}: invalid destination-panel layout at {width}px: {layout}"
            )
    for setting, message in (
        (None, "The portal address is not configured."),
        ("javascript:alert(1)", "This deployment's portal address is invalid."),
    ):
        page.context.route(
            "**/config.js",
            _config_route(_config_script(api_port, portal_url=setting, console_access=True)),
        )
        page.reload()
        page.get_by_text("Portal link unavailable", exact=True).wait_for()
        page.get_by_text(message, exact=False).wait_for()
        if link.count():
            raise CaptureError(f"{shot.name}: invalid configuration still offers a portal link")
        _assert_no_document_overflow(page, f"{shot.name}: fallback at 320px", expected_width=320)
        sign_out.press("Enter")
        if page.locator("body").get_attribute("data-screenshot-signed-out") != "true":
            raise CaptureError(f"{shot.name}: fallback Sign out did not reach the MSAL fixture")
    print(f"verified {shot.name}: link, role boundary, keyboard, 320px reflow, and URL fallbacks")


def _check_governance_navigation(page: Page, urls: dict[App, str]) -> None:
    """Exercise real guided drafts without publishing, submitting, approving, or model calls."""

    writes: list[str] = []

    def observe(request: BrowserRequest) -> None:
        if (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and "/api/v1/" in request.url
            and not request.url.endswith(("/request-form/preview", "/access-requests/form"))
        ):
            writes.append(f"{request.method} {request.url}")

    page.on("request", observe)
    for theme in ("light", "dark"):
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(urls["console"] + "/entitlements?tab=requestForm")
        page.evaluate("theme => localStorage.setItem('mosaic-theme', theme)", theme)
        page.reload()
        click_button("Edit request form")(page)
        label = page.get_by_role("textbox", name="Question 1 label", exact=True)
        original = label.input_value()
        label.fill(original + " (local draft)")
        click_button("Next: Applicability")(page)
        page.get_by_role("heading", name="Target and preview questions", exact=True).wait_for()
        if not page.get_by_role("heading", name="Target and preview questions").evaluate(
            "element => element === document.activeElement"
        ):
            raise CaptureError("form authoring: the actual step heading did not receive focus")
        select_option("Preview exact offering", "GPT-4o mini (model API)")(page)
        click_button("Preview questions")(page)
        _visible_text(page, "Current draft preview").wait_for()
        click_button("Next: Publish")(page)
        page.get_by_role("heading", name="Review publication", exact=True).wait_for()
        for _ in range(2):
            page.get_by_role("button", name="Previous step", exact=True).click()
        if label.input_value() != original + " (local draft)":
            raise CaptureError("form authoring: step navigation lost the draft")
        for width in (1440, 390, 320):
            page.set_viewport_size({"width": width, "height": 900})
            _assert_no_document_overflow(page, f"form authoring {theme} at {width}px")
        page.get_by_role("button", name="Back", exact=True).click()
        dialog = page.get_by_role("dialog", name="Discard unsaved changes?")
        dialog.get_by_role("button", name="Stay", exact=True).click()
        if label.input_value() != original + " (local draft)":
            raise CaptureError("form authoring: canceling discard lost the draft")
        page.get_by_role("button", name="Back", exact=True).click()
        dialog.get_by_role("button", name="Discard changes", exact=True).click()
        edit = page.get_by_role("button", name="Edit request form", exact=True)
        edit.wait_for()
        page.wait_for_function(
            "() => document.activeElement?.textContent === 'Edit request form'"
        )

        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(urls["portal"] + "/catalog")
        page.evaluate("theme => localStorage.setItem('mosaic-theme', theme)", theme)
        page.reload()
        draft_governance_request(page)
        page.get_by_role("button", name="Back", exact=True).click()
        purpose = page.get_by_role("textbox", name="Intended usage", exact=True)
        if purpose.input_value() != (
            "Summarize synthetic research notes in a demonstration assistant."
        ):
            raise CaptureError("portal form: Back lost the reviewed answer")
        if not page.get_by_role("checkbox", name=re.compile("I acknowledge")).is_checked():
            raise CaptureError("portal form: Back changed the acknowledgment")
        use_cases = page.get_by_role("group", name="Use cases (required)")
        if not use_cases.get_by_role("checkbox", name="Summarization").is_checked():
            raise CaptureError("portal form: Back lost a selected choice")
        custom = page.get_by_role("textbox", name="Custom answer for Use cases", exact=True)
        if custom.input_value() != "Compare drafts with fictional analyst notes.":
            raise CaptureError("portal form: Back lost the custom answer")
        custom.fill("")
        click_button("Next: Review")(page)
        page.wait_for_function(
            "() => document.activeElement?.getAttribute('aria-invalid') === 'true'"
        )
        if not custom.evaluate("(el) => el === document.activeElement"):
            raise CaptureError("portal form: the missing write-in did not receive focus")
        custom.fill("Compare drafts with fictional analyst notes.")
        page.get_by_role("textbox", name="Charge reference", exact=True).press("Enter")
        page.get_by_role("heading", name="Governance questions", exact=True).wait_for()
        for width in (1440, 390, 320):
            page.set_viewport_size({"width": width, "height": 900})
            _assert_no_document_overflow(page, f"portal form {theme} at {width}px")
        page.emulate_media(forced_colors="active")
        _assert_no_document_overflow(page, f"portal form forced colors {theme}")
        page.emulate_media(forced_colors="none")
        stored = page.evaluate(
            "() => JSON.stringify({local: {...localStorage}, session: {...sessionStorage}})"
        )
        if "DEMO-167" in stored or "synthetic research notes" in stored:
            raise CaptureError("portal form: a draft escaped into browser storage")
        if "DEMO-167" in page.url or "synthetic" in page.url:
            raise CaptureError("portal form: a draft escaped into the URL")
        page.get_by_role("button", name="Back to Catalog", exact=True).click()
        discard = page.get_by_role("dialog", name="Discard this access request?")
        discard.get_by_role("button", name="Keep editing", exact=True).click()
        if purpose.input_value() != (
            "Summarize synthetic research notes in a demonstration assistant."
        ):
            raise CaptureError("portal form: canceling discard lost an answer")
        page.get_by_role("button", name="Back to Catalog", exact=True).click()
        discard.get_by_role("button", name="Discard and leave", exact=True).click()
        drawer = page.get_by_role("dialog", name="Access to gpt-4o-mini", exact=True)
        drawer.wait_for()
        selected = drawer.get_by_role("combobox", name="Cost center for GPT-4o mini")
        if not selected.locator("option:checked").inner_text().startswith("General"):
            raise CaptureError("portal form: returning changed the exact charging context")
    if writes:
        raise CaptureError("Guided draft navigation performed an unexpected mutation")
    print("verified governance steps, real heading focus, draft/discard retention, 320px reflow, "
          "both themes, forced colors, storage exclusion, and zero mutations")


def capture(
    shots: Sequence[Shot],
    *,
    output: Path,
    urls: dict[App, str],
    api_port: int,
    logs: Path,
    headed: bool = False,
    check_navigation: bool = False,
    console_access_url: str | None = None,
) -> list[Path]:
    output.mkdir(parents=True, exist_ok=True)
    literals = sorted(
        {
            *SENSITIVE_LITERALS,
            *RESOURCE_NAMES,
            *(name.lower().replace(" ", "-") for name in RESOURCE_NAMES),
        },
        key=len,
        reverse=True,
    )
    written: list[Path] = []
    failures: list[CaptureError] = []
    verified: set[App] = set()
    verified_portal_themes: set[Theme] = set()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not headed)
        try:
            for shot in shots:
                context = browser.new_context(
                    viewport={"width": shot.width, "height": shot.height},
                    device_scale_factor=1,
                    color_scheme=shot.theme,
                    reduced_motion="reduce",
                    locale="en-US",
                    timezone_id="UTC",
                )
                try:
                    context.add_init_script(f"localStorage.setItem('mosaic-theme', '{shot.theme}')")
                    context.route(
                        "**/config.js",
                        _config_route(
                            _config_script(
                                api_port,
                                portal_url=urls["portal"],
                                console_access=shot.console_access,
                            )
                        ),
                    )
                    if shot.console_access:
                        if console_access_url is None:
                            raise CaptureError("Console-access shots require the isolated fixture")
                        context.route(
                            "**/api/v1/console/me",
                            lambda route: route.fulfill(json={"roles": ["User"], "isAdmin": False}),
                        )
                    page = context.new_page()
                    page.set_default_timeout(45_000)
                    page.set_default_navigation_timeout(60_000)
                    url = console_access_url if shot.console_access else urls[shot.app]
                    assert url is not None
                    if shot.delegated_reviewer:
                        url = url.replace("127.0.0.1", "localhost", 1)
                    written.append(_capture_one(page, shot, url, literals, output, logs))
                    if check_navigation and shot.console_access:
                        _check_console_handoff(page, shot, api_port, urls["portal"])
                    if check_navigation and not shot.console_access and shot.app not in verified:
                        verified.add(shot.app)
                        _check_navigation(page, shot.app)
                    if (
                        check_navigation
                        and shot.app == "portal"
                        and shot.theme not in (verified_portal_themes)
                    ):
                        _check_portal_appearance(page, shot.theme)
                        verified_portal_themes.add(shot.theme)
                except (CaptureError, PlaywrightTimeoutError) as error:
                    failures.append(CaptureError(str(error)))
                    print(f"FAILED {error}", file=sys.stderr)
                finally:
                    context.close()
            if check_navigation and any("request-form" in shot.name for shot in shots):
                context = browser.new_context(
                    viewport={"width": 1440, "height": 900}, reduced_motion="reduce",
                )
                try:
                    context.route("**/config.js", _config_route(
                        _config_script(api_port, portal_url=urls["portal"])
                    ))
                    _check_governance_navigation(context.new_page(), urls)
                finally:
                    context.close()
        finally:
            browser.close()
    if failures:
        raise CaptureError(f"{len(failures)} of {len(shots)} shots failed; see the errors above")
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture MOSAIC's README screenshots.")
    parser.add_argument(
        "--only", action="append", default=[], metavar="SHOT", help="Capture only this shot"
    )
    parser.add_argument("--output", type=Path, default=OUTPUT_DIR)
    parser.add_argument(
        "--logs-dir",
        type=Path,
        help="Keep server logs and unredacted failure captures in this dedicated directory",
    )
    parser.add_argument("--api-port", type=int, default=18000)
    parser.add_argument("--console-port", type=int, default=15173)
    parser.add_argument("--portal-port", type=int, default=15174)
    parser.add_argument("--console-access-port", type=int, default=15175)
    parser.add_argument("--headed", action="store_true", help="Show the browser while capturing")
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Serve existing production builds instead of Vite dev",
    )
    parser.add_argument(
        "--check-navigation", action="store_true", help="Verify desktop and mobile shell behavior"
    )
    parser.add_argument(
        "--reuse-servers",
        action="store_true",
        help="Use a demo API and apps already running on the given ports instead of starting them",
    )
    parser.add_argument("--list", action="store_true", help="List the shots and exit")
    args = parser.parse_args(argv)

    if args.list:
        for shot in SHOTS:
            print(f"{shot.name:28} {shot.app:8} {shot.theme:6} {shot.path}")
        return 0
    unknown = set(args.only) - {shot.name for shot in SHOTS}
    if unknown:
        parser.error(f"unknown shots: {', '.join(sorted(unknown))}")
    shots = [shot for shot in SHOTS if not args.only or shot.name in args.only]
    needs_console_access = any(shot.console_access for shot in shots)
    needs_normal_apps = any(not shot.console_access for shot in shots)
    if not args.reuse_servers:
        ports = (
            (args.api_port, args.console_port, args.portal_port)
            if needs_normal_apps
            else (args.api_port,)
        )
        for port in ports:
            if not _port_free(port):
                parser.error(f"port {port} is in use; pick another with the --*-port options")
    if needs_console_access and not _port_free(args.console_access_port):
        parser.error("--console-access-port is in use; pick another fixture port")

    # Keep scratch data in the project's ignored cache, never in a shared system temp folder.
    logs = (
        args.logs_dir.resolve()
        if args.logs_dir
        else REPO_ROOT / "scripts" / "screenshots" / "__pycache__" / f"capture-{time.time_ns()}"
    )
    if not logs.is_relative_to(REPO_ROOT) or logs.is_relative_to(args.output.resolve()):
        parser.error("--logs-dir must be a dedicated project-local directory outside --output")
    logs.mkdir(parents=True, exist_ok=False)
    _ensure_chromium()
    api = [
        sys.executable,
        "-m",
        "scripts.screenshots.demo_api",
        "--port",
        str(args.api_port),
        "--console-port",
        str(args.console_port),
        "--portal-port",
        str(args.portal_port),
    ]
    urls: dict[App, str] = {
        "console": f"http://127.0.0.1:{args.console_port}",
        "portal": f"http://127.0.0.1:{args.portal_port}",
    }
    apps: dict[App, tuple[Path, int]] = {
        "console": (REPO_ROOT / "apps" / "web", args.console_port),
        "portal": (REPO_ROOT / "apps" / "portal", args.portal_port),
    }
    try:
        with contextlib.ExitStack() as stack:
            if not args.reuse_servers:
                stack.enter_context(
                    _running(
                        "api", api, REPO_ROOT, f"http://127.0.0.1:{args.api_port}/healthz", logs
                    )
                )
                if needs_normal_apps:
                    for app, (app_dir, port) in apps.items():
                        stack.enter_context(
                            _running(
                                app, _vite(app_dir, port, args.preview), app_dir, urls[app], logs
                            )
                        )
            console_access_url = None
            if needs_console_access:
                console_access_url = f"http://127.0.0.1:{args.console_access_port}"
                stack.enter_context(
                    _running(
                        "console-access",
                        _console_access_vite(args.console_access_port),
                        REPO_ROOT,
                        console_access_url,
                        logs,
                    )
                )
            capture(
                shots,
                output=args.output,
                urls=urls,
                api_port=args.api_port,
                logs=logs,
                headed=args.headed,
                check_navigation=args.check_navigation,
                console_access_url=console_access_url,
            )
    except Exception:
        print(f"Screenshot capture failed. Server logs and debug captures: {logs}", file=sys.stderr)
        raise
    shutil.rmtree(logs, ignore_errors=True)
    for stale in _stale_images(args.output):
        print(f"warning: {stale.name} is not in SHOTS; delete it if nothing embeds it anymore")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
