"""HTTP API: POST /v1/code turns an authorize URL + credentials into a code."""
import asyncio
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from playwright.async_api import async_playwright
from pydantic import BaseModel, SecretStr

from .login import LoginError, get_code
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
ALLOWED = [s.strip().lower() for s in os.environ.get(
    "ALLOWED_HOST_SUFFIXES",
    "citroen.com,peugeot.com,driveds.com,opel.com,vauxhall.co.uk,stellantis.com,mpsa.com",
).split(",") if s.strip()]
TIMEOUT_S = float(os.environ.get("LOGIN_TIMEOUT_S", "60"))
SLOTS = asyncio.Semaphore(int(os.environ.get("MAX_CONCURRENT_LOGINS", "1")))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("stellantis_login")

STATUS = {"invalid_credentials": 422, "captcha": 422, "unexpected_page": 502, "timeout": 504}


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with async_playwright() as pw:
        # Docker gives /dev/shm only 64 MB by default, too little for Chromium.
        app.state.browser = await pw.chromium.launch(
            headless=True, args=["--disable-dev-shm-usage"])
        yield
        await app.state.browser.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)


class CodeRequest(BaseModel):
    authorize_url: str
    email: str
    password: SecretStr  # never appears in reprs or logs


MESSAGES = {
    "unauthorized": "Wrong or missing login service token",
    "bad_request": "Invalid login URL",
    "invalid_credentials": "Email or password rejected",
    "captcha": "Captcha required: use manual mode",
    "unexpected_page": "Unrecognised login page",
    "timeout": "Login timed out",
}


def error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status)


def compat_error(status: int, code: str) -> JSONResponse:
    # The integration shows non-2xx bodies as f"{message} - {code}".
    return JSONResponse({"message": MESSAGES.get(code, code), "code": status},
                        status_code=status)


def token_ok(given: str | None) -> bool:
    return not API_TOKEN or hmac.compare_digest(given or "", API_TOKEN)


async def run_login(request: Request, authorize_url: str, email: str,
                    password: str) -> tuple[int, str, str | None]:
    """Return (status, code_or_error_name, redirect_uri)."""
    try:
        redirect_uri = expected_redirect(authorize_url, ALLOWED)
    except BadRequest as e:
        log.info("bad request: %s", e)
        return 400, "bad_request", None
    async with SLOTS:
        try:
            result = await get_code(request.app.state.browser, authorize_url,
                                    redirect_uri, email, password, TIMEOUT_S)
        except LoginError as e:
            log.info("login failed: %s", e.code)
            return STATUS.get(e.code, 502), e.code, None
    log.info("login ok")
    return 200, result, redirect_uri


@app.get("/health")
async def health():
    return {"ok": True}


@app.post("/v1/code")
async def code(body: CodeRequest, request: Request,
               x_api_token: str | None = Header(default=None)):
    if not token_ok(x_api_token):
        return error(401, "unauthorized")
    status, value, redirect_uri = await run_login(
        request, body.authorize_url, body.email, body.password.get_secret_value())
    if status != 200:
        return error(status, value)
    return {"code": value, "redirect_uri": redirect_uri}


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
        return compat_error(401, "unauthorized")
    status, value, _ = await run_login(request, body.url, body.email,
                                       body.password.get_secret_value())
    if status != 200:
        return compat_error(status, value)
    return {"code": value}


@app.post("/v1/interactive")
async def interactive():
    # TODO: headed Chromium under Xvfb, streamed via noVNC on the Ingress page.
    return error(501, "not_implemented")
