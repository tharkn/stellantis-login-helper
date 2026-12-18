"""Probe a brand's login pages without a real account.

    python scripts/probe_login_page.py '<authorize URL>'            # page checks only
    python scripts/probe_login_page.py '<authorize URL>' --wrong-password

Reports the hosts the login goes through, which of the helper's selectors are
found, and (with --wrong-password) how the page rejects a made-up account.
It never uses real credentials: see AGENTS.md before doing a real login.
"""
import argparse
import asyncio
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from playwright.async_api import async_playwright  # noqa: E402

from stellantis_login.login import SEL, LoginError, _type, _submit, _visible, get_code  # noqa: E402

FAKE_EMAIL = "nobody@example.com"
FAKE_PASSWORD = "Wrong-Password-123!"


async def main(url: str, wrong_password: bool) -> None:
    redirect = (parse_qs(urlparse(url).query).get("redirect_uri") or [""])[0]
    print(f"redirect_uri: {redirect or '(missing!)'}")
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await (await browser.new_context(locale="en-GB")).new_page()
        hosts: list[str] = []
        page.on("framenavigated", lambda f: f == page.main_frame and hosts.append(urlparse(f.url).netloc))
        t = time.time()
        await page.goto(url, wait_until="domcontentloaded")
        try:
            await page.locator(SEL["password"]).filter(visible=True).first.wait_for(timeout=45000)
        except Exception:
            pass
        print(f"login page after {time.time() - t:.1f}s: {page.url.split('?')[0]}")
        print("hosts visited:", " -> ".join(dict.fromkeys(hosts)))
        for name in ("email", "password", "submit", "consent", "captcha", "error"):
            print(f"  selector {name:9} visible: {await _visible(page, SEL[name])}")
        badge = await page.locator(".grecaptcha-badge").count()
        print(f"  invisible reCAPTCHA badge present: {bool(badge)} (normal, not a challenge)")

        if wrong_password:
            await _type(page, SEL["email"], FAKE_EMAIL)
            await _type(page, SEL["password"], FAKE_PASSWORD)
            await _submit(page)
            await asyncio.sleep(8)
            errors = await page.evaluate("""() => [...document.querySelectorAll(
                    '[class*=error i], [role=alert]')]
                .filter(e => e.offsetParent !== null && e.innerText.trim())
                .map(e => e.className + ' :: ' + e.innerText.trim().slice(0, 100))""")
            print("visible error elements after a made-up login:")
            for e in errors[:8]:
                print("  ", e)
            await page.context.close()
            t = time.time()
            try:
                await get_code(browser, url, redirect, FAKE_EMAIL, FAKE_PASSWORD, 60)
                print("get_code: returned a code for a made-up account?!")
            except LoginError as e:
                print(f"get_code: {type(e).__name__} ({e.code}) after {time.time() - t:.1f}s: {e}")
        await browser.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("authorize_url")
    ap.add_argument("--wrong-password", action="store_true",
                    help=f"submit {FAKE_EMAIL} with a wrong password (two attempts)")
    args = ap.parse_args()
    asyncio.run(main(args.authorize_url, args.wrong_password))
