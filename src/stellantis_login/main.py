"""HTTP API: POST /v1/code turns an authorize URL + credentials into a code."""
import asyncio
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from playwright.async_api import async_playwright
from prometheus_client import make_asgi_app
from pydantic import BaseModel, SecretStr

from . import metrics, probe
from .login import (AccountLocked, Captcha, InvalidCredentials, LoginError,
                    LoginRejected, get_code)
from .redirect import BadRequest, expected_redirect

# As a HA add-on, options arrive in /data/options.json; map them onto env vars.
if os.path.exists("/data/options.json"):
    with open("/data/options.json") as f:
        options = json.load(f)
    if options.pop("debug_screenshots", False):
        os.environ.setdefault("DEBUG_DIR", "/share/stellantis_login_debug")
    for key, value in options.items():
        if value not in ("", None):
            os.environ.setdefault(key.upper(), str(value))

API_TOKEN = os.environ.get("API_TOKEN", "")
# Only MyCitroën has been tested. Other brands (peugeot.com, driveds.com,
# opel.com, vauxhall.co.uk) can be enabled here at your own risk; see AGENTS.md.
ALLOWED = [s.strip().lower() for s in os.environ.get(
    "ALLOWED_HOST_SUFFIXES", "citroen.com",
).split(",") if s.strip()]
TIMEOUT_S = float(os.environ.get("LOGIN_TIMEOUT_S", "90"))
PROBE_INTERVAL_S = float(os.environ.get("PROBE_INTERVAL_S", "3600"))  # 0 disables
PROBE_URL = os.environ.get("PROBE_URL", probe.DEFAULT_URL)
SLOTS = asyncio.Semaphore(int(os.environ.get("MAX_CONCURRENT_LOGINS", "1")))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("stellantis_login")

STATUS = {"invalid_credentials": 422, "captcha": 422, "account_locked": 422,
          "login_rejected": 422, "unexpected_page": 502, "timeout": 504}


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with async_playwright() as pw:
        # Docker gives /dev/shm only 64 MB by default, too little for Chromium.
        app.state.browser = await pw.chromium.launch(
            headless=True, args=["--disable-dev-shm-usage"])
        task = None
        if PROBE_INTERVAL_S > 0:
            task = asyncio.create_task(
                probe.probe_forever(app.state.browser, PROBE_URL, PROBE_INTERVAL_S, SLOTS))
        yield
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await app.state.browser.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
# No token on /metrics: it only holds outcomes, durations and timestamps.
app.add_route("/metrics", make_asgi_app())


class CodeRequest(BaseModel):
    authorize_url: str
    email: str
    password: SecretStr  # never appears in reprs or logs


MESSAGES = {
    "unauthorized": "Wrong or missing login service token",
    "bad_request": "Invalid login URL",
    "invalid_credentials": "Email or password rejected",
    "captcha": "Captcha required: use manual mode",
    "account_locked": "Account temporarily locked: try again later",
    "login_rejected": "Login rejected by the login page",
    "unexpected_page": "Unrecognised login page",
    "timeout": "Login timed out",
    "error": "Login service error",
}


def error(status: int, code: str, detail: str | None = None) -> JSONResponse:
    body = {"error": code}
    if detail:
        body["detail"] = detail
    return JSONResponse(body, status_code=status)


def compat_error(status: int, code: str, detail: str | None = None) -> JSONResponse:
    # The integration shows non-2xx bodies as f"{message} - {code}".
    message = MESSAGES.get(code, code)
    if detail:
        message = f"{message} ({detail})"
    return JSONResponse({"message": message, "code": status}, status_code=status)


def token_ok(given: str | None) -> bool:
    return not API_TOKEN or hmac.compare_digest(given or "", API_TOKEN)


async def run_login(request: Request, authorize_url: str, email: str,
                    password: str) -> tuple[int, str, str | None]:
    """Return (status, code, redirect_uri) or (status, error_name, detail).

    detail is the login page's own error message, when it showed one.
    """
    try:
        redirect_uri = expected_redirect(authorize_url, ALLOWED)
    except BadRequest as e:
        log.info("bad request: %s", e)
        metrics.record_attempt("bad_request", None, time.time())
        return 400, "bad_request", None
    async with SLOTS:
        start = time.monotonic()
        log.info("login started")

        def on_step(step: str) -> None:
            elapsed = time.monotonic() - start
            metrics.STEP.labels(step).observe(elapsed)
            log.info("reached %s after %.1fs", step, elapsed)

        metrics.IN_PROGRESS.inc()
        try:
            result = await get_code(request.app.state.browser, authorize_url,
                                    redirect_uri, email, password, TIMEOUT_S, on_step)
        except LoginError as e:
            elapsed = time.monotonic() - start
            log.info("login failed: %s after %.1fs", e.code, elapsed)
            metrics.record_attempt(e.code if e.code in metrics.RESULTS else "error",
                                   elapsed, time.time())
            page_message = isinstance(e, (InvalidCredentials, Captcha, AccountLocked,
                                          LoginRejected))
            return STATUS.get(e.code, 502), e.code, (str(e) or None) if page_message else None
        except Exception as e:  # browser crash, network error...: still count it
            elapsed = time.monotonic() - start
            log.warning("login error: %s after %.1fs", type(e).__name__, elapsed)
            metrics.record_attempt("error", elapsed, time.time())
            return 502, "error", None
        finally:
            metrics.IN_PROGRESS.dec()
    elapsed = time.monotonic() - start
    log.info("login ok after %.1fs", elapsed)
    metrics.record_attempt("ok", elapsed, time.time())
    return 200, result, redirect_uri


@app.get("/health")
async def health():
    return {"ok": True}


@app.post("/v1/code")
async def code(body: CodeRequest, request: Request,
               x_api_token: str | None = Header(default=None)):
    if not token_ok(x_api_token):
        metrics.record_attempt("unauthorized", None, time.time())
        return error(401, "unauthorized")
    status, value, extra = await run_login(
        request, body.authorize_url, body.email, body.password.get_secret_value())
    if status != 200:
        return error(status, value, extra)
    return {"code": value, "redirect_uri": extra}


class CompatRequest(BaseModel):
    url: str
    email: str
    password: SecretStr
    # Accepted for compatibility with the existing worker, ignored here.
    timeout_page: int | None = None
    timeout_input: int | None = None
    debug: bool | None = None


@app.post("/")
async def compat(body: CompatRequest, request: Request, token: str | None = None):
    """What the Stellantis Vehicles integration calls today.

    Set the integration's "Login service URL" to http://<host>:8099/ (add
    ?token=<API_TOKEN> when a token is configured: it can't send headers).
    """
    if not token_ok(token or request.headers.get("x-api-token")):
        metrics.record_attempt("unauthorized", None, time.time())
        return compat_error(401, "unauthorized")
    status, value, extra = await run_login(request, body.url, body.email,
                                           body.password.get_secret_value())
    if status != 200:
        return compat_error(status, value, extra)
    return {"code": value}


@app.post("/v1/interactive")
async def interactive():
    # TODO: headed Chromium under Xvfb, streamed via noVNC on the Ingress page.
    return error(501, "not_implemented")
