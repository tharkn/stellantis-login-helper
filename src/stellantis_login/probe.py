"""Periodic check of the login page, without credentials.

Logins are rare (only when Home Assistant has to log in again), so a broken
workflow would otherwise only show up when a real login fails. The probe
catches the usual causes early: login page changed, DNS or network trouble,
far-away endpoints, a broken browser.
"""
import asyncio
import logging
import re
import socket
import time
from urllib.parse import urlparse

from playwright.async_api import Browser

from . import metrics
from .login import SEL

log = logging.getLogger(__name__)


def _why(e: BaseException) -> str:
    """One-line, log-safe reason: the error's first line, query strings removed.

    Playwright puts the cause on the first line (net::ERR_CONNECTION_RESET,
    Timeout 60000ms exceeded); the rest is a call log. URLs lose their query
    string so no parameter ever reaches the log.
    """
    first = (str(e).strip().splitlines() or [""])[0]
    first = re.sub(r"(https?://[^\s?#]+)[?#]\S*", r"\1", first).strip()
    return f"{type(e).__name__}: {first[:200]}" if first else type(e).__name__

# The MyCitroën app's public authorize URL (client id from the Stellantis
# Vehicles integration's configs.json). Loading it does not log anyone in.
DEFAULT_URL = ("https://idpcvs.citroen.com/am/oauth2/authorize"
               "?client_id=5364defc-80e6-447b-bec6-4af8d1542cae&response_type=code"
               "&redirect_uri=mymacsdk://oauth2redirect/fr&scope=openid%20profile%20email"
               "&locale=fr-FR")


async def probe_once(browser: Browser, url: str, timeout_s: float = 60) -> bool:
    """Run one probe, update the probe metrics, return whether it passed."""
    u = urlparse(url)
    host = u.hostname or ""
    port = u.port or (443 if u.scheme == "https" else 80)
    loop = asyncio.get_running_loop()
    metrics.PROBE_LAST.set_to_current_time()
    phase = "dns"
    try:
        t = time.monotonic()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        metrics.PROBE_SECONDS.labels("dns").set(time.monotonic() - t)

        phase = "connect"
        t = time.monotonic()
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(infos[0][4][0], port), timeout=10)
        writer.close()
        metrics.PROBE_SECONDS.labels("connect").set(time.monotonic() - t)

        phase = "login_page"
        t = time.monotonic()
        context = await browser.new_context(locale="en-GB")
        try:
            page = await context.new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
            await page.locator(SEL["password"]).filter(visible=True).first.wait_for(
                timeout=timeout_s * 1000)
        finally:
            await context.close()
        metrics.PROBE_SECONDS.labels("login_page").set(time.monotonic() - t)
    except Exception as e:
        reason = phase if phase in metrics.PROBE_PHASES else "error"
        metrics.PROBE_FAILURES.labels(reason).inc()
        metrics.PROBE_OK.set(0)
        log.warning("probe failed at %s: %s", phase, _why(e))
        return False
    metrics.PROBE_OK.set(1)
    log.info("probe ok: dns %.2fs, connect %.2fs, login page %.1fs",
             *(metrics.PROBE_SECONDS.labels(p)._value.get() for p in metrics.PROBE_PHASES))
    return True


async def probe_forever(browser: Browser, url: str, interval_s: float,
                        slots: asyncio.Semaphore) -> None:
    """Probe every interval_s, skipping a round while a real login runs."""
    await asyncio.sleep(10)  # let the service settle after startup
    while True:
        if slots.locked():
            log.info("probe skipped: a login is running")
        else:
            async with slots:
                await probe_once(browser, url)
        await asyncio.sleep(interval_s)
