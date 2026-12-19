"""End-to-end login loop against a local mock of the Gigya login + consent pages.

Needs Playwright's Chromium (`playwright install chromium`); skipped otherwise.
"""
import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.async_api import async_playwright

from stellantis_login.login import (AccountLocked, Captcha, InvalidCredentials, LoginRejected,
                                    get_code)

REDIRECT = "mymacsdk://oauth2redirect/fr"

LOGIN = b"""<html><body>
<div class="grecaptcha-badge" style="width:256px;height:60px">badge</div>
<form id="gigya-login-form" onsubmit="return go(event)">
  <input name="username"><input name="password" type="password">
  <div class="gigya-error-msg gigya-form-error-msg" id="err"></div>
  <input type="submit" value="Login">
</form>
<script>
let submits = 0;
function go(e) {
  e.preventDefault(); submits++;
  const f = document.forms[0];
  if (submits > 1) { document.title = 'DOUBLE-SUBMIT'; return false; }
  // Gigya-like: background request, form stays visible, then navigates.
  setTimeout(() => {
    if (f.password.value === 'right' && f.username.value === 'me@x.com') {
      location = '/consent'; return;
    }
    // Same markup as the live MyCitroen page: the code is a class.
    const codes = {captcha: ['401020', 'Captcha required'],
                   locked: ['403120', 'Account temporarily locked'],
                   odd: ['400006', 'Something else']};
    const [code, msg] = codes[f.password.value] || ['403042', 'Identifiant ou mot de passe invalide'];
    const err = document.getElementById('err');
    err.textContent = msg;
    err.className += ' gigya-error-code-' + code + ' gigya-error-msg-active';
  }, 1500);
  return false;
}
</script>
<style>.gigya-error-msg{display:none}.gigya-error-msg-active{display:block}</style>
</body></html>"""

CONSENT = b"""<html><body><form id="cvs_from" method="post" action="/authorize-done">
<input type="submit" value="Accept"></form></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body: bytes, status=200, headers=()):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        self._send(CONSENT if path == "/consent" else LOGIN)

    def do_POST(self):
        self._send(b"", 302, [("Location", REDIRECT + "?code=TEST-CODE&scope=openid")])


@pytest.fixture(scope="module")
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/authorize"
    srv.shutdown()


async def _login(url, email, password):
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(headless=True)
        except Exception as e:
            pytest.skip(f"Chromium not installed: {e}")
        try:
            return await get_code(browser, url, REDIRECT, email, password, 30)
        finally:
            await browser.close()


def test_full_flow_returns_code(server):
    assert asyncio.run(_login(server, "me@x.com", "right")) == "TEST-CODE"


def test_wrong_password_is_invalid_credentials_not_resubmitted(server):
    with pytest.raises(InvalidCredentials) as e:
        asyncio.run(_login(server, "me@x.com", "wrong"))
    assert str(e.value) == "Identifiant ou mot de passe invalide [403042]"


@pytest.mark.parametrize("password, error", [
    ("captcha", Captcha), ("locked", AccountLocked), ("odd", LoginRejected),
])
def test_gigya_error_codes(server, password, error):
    with pytest.raises(error):
        asyncio.run(_login(server, "me@x.com", password))


def test_probe_passes_on_login_page_and_fails_without_form(server):
    from stellantis_login import metrics
    from stellantis_login.probe import probe_once

    async def run(url):
        async with async_playwright() as pw:
            try:
                browser = await pw.chromium.launch(headless=True)
            except Exception as e:
                pytest.skip(f"Chromium not installed: {e}")
            try:
                return await probe_once(browser, url, timeout_s=3)
            finally:
                await browser.close()

    assert asyncio.run(run(server)) is True
    assert metrics.PROBE_OK._value.get() == 1
    before = metrics.PROBE_FAILURES.labels("login_page")._value.get()
    assert asyncio.run(run(server.replace("/authorize", "/consent"))) is False
    assert metrics.PROBE_OK._value.get() == 0
    assert metrics.PROBE_FAILURES.labels("login_page")._value.get() == before + 1


def test_probe_failure_reason_is_one_safe_line():
    from stellantis_login.probe import _why

    reset = Exception("Page.goto: net::ERR_CONNECTION_RESET at "
                      "https://idp.example/am/oauth2/authorize?client_id=x&state=secret\n"
                      "Call log:\n  - navigating to ...")
    assert _why(reset) == ("Exception: Page.goto: net::ERR_CONNECTION_RESET at "
                           "https://idp.example/am/oauth2/authorize")
    assert _why(TimeoutError()) == "TimeoutError"
    assert len(_why(Exception("x" * 500))) <= len("Exception: ") + 200


def test_probe_logs_why_it_failed(server, caplog):
    from stellantis_login.probe import probe_once

    async def run(url):
        async with async_playwright() as pw:
            try:
                browser = await pw.chromium.launch(headless=True)
            except Exception as e:
                pytest.skip(f"Chromium not installed: {e}")
            try:
                return await probe_once(browser, url, timeout_s=2)
            finally:
                await browser.close()

    with caplog.at_level("WARNING", logger="stellantis_login.probe"):
        assert asyncio.run(run(server.replace("/authorize", "/consent") + "?q=secret")) is False
    msg = caplog.records[-1].getMessage()
    assert msg.startswith("probe failed at login_page: TimeoutError: ") and "Timeout" in msg
    assert "secret" not in msg and "\n" not in msg
