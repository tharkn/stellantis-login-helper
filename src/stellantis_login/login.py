"""Drive the Stellantis login in headless Chromium and catch the app redirect."""
import asyncio
import logging
import os
import time

from typing import Callable

from playwright.async_api import Browser, Page, Request, Response

from .redirect import code_from

log = logging.getLogger(__name__)


class LoginError(Exception):
    code = "login_error"


class InvalidCredentials(LoginError):
    code = "invalid_credentials"


class Captcha(LoginError):
    code = "captcha"


class UnexpectedPage(LoginError):
    code = "unexpected_page"


class Timeout(LoginError):
    code = "timeout"


class AccountLocked(LoginError):
    code = "account_locked"


class LoginRejected(LoginError):
    """The login page showed an error we have no specific mapping for."""
    code = "login_rejected"


# Gigya (SAP Customer Data Cloud) error codes, read from the active error
# element's `gigya-error-code-<n>` class.
GIGYA_ERRORS = {
    "403042": InvalidCredentials,  # seen live on MyCitroën: "Identifiant ou mot de passe invalide"
    "401020": Captcha,             # "Login failed, captcha required" (not seen live)
    "401021": Captcha,             # "Login failed, wrong captcha" (SAP-documented, not seen live)
    "400021": Captcha,             # "CAPTCHA verification failed" (SAP-documented, not seen live)
    "403120": AccountLocked,       # "Account temporarily locked" (may never be returned: SAP
                                   #  notes locked accounts can come back as 403042 instead)
}


# Known-good selectors (Gigya login form, CVS consent form) come first; the
# generic ones after them are fallbacks in case the pages change. The Gigya
# error selector was verified on MyCitroën with a wrong password; the captcha
# challenge selector has never been seen live.
SEL = {
    "email": '#gigya-login-form input[name="username"], '
             "input[type=email], input[name*=mail i], input[name=username]",
    "password": '#gigya-login-form input[name="password"], input[type=password]',
    "submit": '#gigya-login-form input[type="submit"], '
              "button[type=submit], input[type=submit]",
    "consent": '#cvs_from input[type="submit"], '
               "button:has-text('Accept'), button:has-text('Accepter'), button:has-text('Valider'), "
               "button:has-text('Authorize'), button:has-text('Autoriser')",
    # Only a *challenge* counts. The login page always shows the invisible
    # reCAPTCHA badge (iframe .../recaptcha/api2/anchor, div.grecaptcha-badge),
    # which must not be treated as a captcha.
    "captcha": 'iframe[src*="recaptcha/api2/bframe"], iframe[src*="recaptcha/enterprise/bframe"], '
               'iframe[src*="hcaptcha"][src*="frame=challenge"]',
    "error": ".gigya-error-msg-active, [role=alert], .alert-danger",
}


StepCallback = Callable[[str], None]


async def get_code(browser: Browser, authorize_url: str, redirect_uri: str,
                   email: str, password: str, timeout_s: float,
                   on_step: StepCallback | None = None) -> str:
    """Log in and return the authorization code. Raises a LoginError subclass.

    on_step is called with "login_page", "password", "consent" and "code" as
    each step is reached (for metrics and logs).
    """
    on_step = on_step or (lambda step: None)
    context = await browser.new_context(locale="en-GB")  # fresh, in-memory profile
    page = await context.new_page()
    found: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    def offer(url: str | None) -> None:
        code = code_from(url, redirect_uri)
        if code and not found.done():
            found.set_result(code)

    # 1. The 3xx response whose Location is the app redirect (the main path).
    async def on_response(resp: Response) -> None:
        if 300 <= resp.status < 400:
            offer(await resp.header_value("location"))

    # 2. Chromium can't load the custom scheme, so that request fails.
    def on_request_failed(req: Request) -> None:
        offer(req.url)

    page.on("response", lambda r: asyncio.ensure_future(on_response(r)))
    page.on("requestfailed", on_request_failed)
    page.on("request", lambda r: offer(r.url))
    # 3. JS-driven redirects.
    page.on("framenavigated", lambda f: offer(f.url))

    try:
        async with asyncio.timeout(timeout_s):
            try:
                await page.goto(authorize_url, wait_until="domcontentloaded")
            except Exception:
                if not found.done():
                    raise
            await _drive(page, email, password, found, on_step)
            code = await found
            on_step("code")
            return code
    except TimeoutError:
        raise Timeout("no code before the time limit") from None
    finally:
        await context.close()


STALL_S = 25      # give up if nothing changes for this long
POLL_S = 0.5


async def _drive(page: Page, email: str, password: str, found: asyncio.Future,
                 on_step: StepCallback = lambda step: None) -> None:
    """Act on whatever page is showing until the code arrives.

    Each step (email, password, consent) is acted on at most once: Gigya submits
    the form in the background without a page load, so the form stays visible
    for a while after submitting and must not be filled in again.
    """
    done: set[str] = set()
    last_url = page.url
    last_change = asyncio.get_running_loop().time()

    while not found.done():
        now = asyncio.get_running_loop().time()
        if page.url != last_url:
            last_url, last_change = page.url, now

        if await _visible(page, SEL["captcha"]):
            raise Captcha("captcha challenge shown")
        if "password" in done and await _visible(page, SEL["error"]):
            raise await _login_error(page)

        action = None
        if "consent" not in done and await _visible(page, SEL["consent"]):
            log.info("consent page: accepting")
            await _shown(page, SEL["consent"]).click()
            action = "consent"
        elif "password" not in done and await _visible(page, SEL["password"]):
            if "email" not in done:
                on_step("login_page")
            if await _visible(page, SEL["email"]):
                await _type(page, SEL["email"], email)
            await _type(page, SEL["password"], password)
            await _submit(page)
            action = "password"
        elif ("email" not in done and "password" not in done
              and await _visible(page, SEL["email"])):  # two-step login: email first
            on_step("login_page")
            await _type(page, SEL["email"], email)
            await _submit(page)
            action = "email"

        if action:
            log.info("step done: %s", action)
            if action in ("password", "consent"):
                on_step(action)
            done.add(action)
            last_change = now
        elif now - last_change > STALL_S:
            log.warning("stuck on %s after %s", page.url.split("?")[0], sorted(done) or "nothing")
            await _save_debug(page)
            raise UnexpectedPage(page.url.split("?")[0])

        await asyncio.wait({found}, timeout=POLL_S)


async def _login_error(page: Page) -> LoginError:
    """Turn the page's visible error message into the matching LoginError."""
    el = _shown(page, SEL["error"])
    try:
        text = " ".join((await el.inner_text()).split())[:200]
        classes = await el.get_attribute("class") or ""
    except Exception:
        text, classes = "", ""
    code = next((c.rsplit("-", 1)[1] for c in classes.split()
                 if c.startswith("gigya-error-code-")), "")
    cls = GIGYA_ERRORS.get(code, LoginRejected if code else InvalidCredentials)
    log.info("login page error %s: %s", code or "(no code)", text)
    return cls(f"{text} [{code}]" if code else text)


async def _type(page: Page, selector: str, text: str) -> None:
    """Type key by key (like a person), so the page's own validation sees it."""
    field = _shown(page, selector)
    await field.click()
    await field.fill("")
    await field.press_sequentially(text, delay=40)


async def _save_debug(page: Page) -> None:
    """If DEBUG_DIR is set, keep a screenshot and the visible text of the page."""
    folder = os.environ.get("DEBUG_DIR")
    if not folder:
        return
    try:
        os.makedirs(folder, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        await page.screenshot(path=os.path.join(folder, f"{stamp}.png"), full_page=True)
        text = await page.locator("body").inner_text()
        with open(os.path.join(folder, f"{stamp}.txt"), "w") as f:
            f.write(page.url.split("?")[0] + "\n\n" + text)
        log.info("debug saved: %s/%s.*", folder, stamp)
    except Exception as e:  # diagnostics must never hide the real error
        log.info("debug save failed: %s", e)


def _shown(page: Page, selector: str):
    """First *visible* match: Gigya pages keep many hidden inputs and error divs."""
    return page.locator(selector).filter(visible=True).first


async def _visible(page: Page, selector: str) -> bool:
    try:
        return await _shown(page, selector).is_visible()
    except Exception:
        return False


async def _submit(page: Page) -> None:
    if await _visible(page, SEL["submit"]):
        await _shown(page, SEL["submit"]).click()
    else:
        await page.keyboard.press("Enter")
