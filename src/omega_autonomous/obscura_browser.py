"""Read-only public-web observation through an authenticated Obscura CDP service."""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from omega_autonomous.config import settings
from omega_autonomous.policy import PolicyDecision, evaluate_action
from omega_autonomous.worker import TaskContext


class ObscuraConfigurationError(RuntimeError):
    """Raised when the remote Obscura browser is not configured."""


def validate_public_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("url must be a string no longer than 2048 characters")
    target = value.strip()
    parsed = urlsplit(target)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only absolute public HTTP(S) URLs are supported")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URLs containing embedded credentials are not allowed")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError("Local and private network targets are not allowed")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ValueError("Local, private, reserved and non-public IP targets are not allowed")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("Invalid URL port") from exc
    return target


def observe_public_page(context: TaskContext) -> dict:
    """Navigate to a public page and return bounded text; never interact with page controls."""
    context.raise_if_cancelled()
    if evaluate_action("public_webpage.read") is not PolicyDecision.ALLOW:
        raise PermissionError("OMEGA policy does not allow public webpage observation")
    if not settings.obscura_cdp_url or not settings.obscura_cdp_token:
        raise ObscuraConfigurationError("Obscura is not configured on this worker")
    target = validate_public_url(context.payload.get("url"))
    token = settings.obscura_cdp_token.get_secret_value()
    if len(token.encode("utf-8")) < 32:
        raise ObscuraConfigurationError("Obscura CDP token must contain at least 32 bytes")

    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(
            settings.obscura_cdp_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=15_000,
        )
        try:
            browser_context = browser.new_context()
            page = browser_context.new_page()
            page.set_default_navigation_timeout(settings.obscura_navigation_timeout_ms)
            response = page.goto(target, wait_until="domcontentloaded")
            context.raise_if_cancelled()
            title = page.title()
            text = page.locator("body").inner_text(timeout=5_000)
            limit = settings.obscura_max_text_chars
            return {
                "engine": "obscura",
                "requested_url": target,
                "final_url": page.url,
                "http_status": response.status if response else None,
                "title": title[:500],
                "text": text[:limit],
                "truncated": len(text) > limit,
            }
        finally:
            browser.close()
