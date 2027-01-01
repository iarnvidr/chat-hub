"""Owner-initiated ChatGPT connection in the isolated server profile.

Only ChatGPT's email sign-in is supported. Never follow a federated sign-in,
accept a password or handle a third-party identity provider's challenge.
"""
import asyncio
import re
import time
from urllib.parse import urlsplit

from browser import ACCOUNT, LOGIN_BUTTON
from policy import START_URL

EMAIL = 'input[type="email"]:visible'
VERIFY = 'input[autocomplete="one-time-code"]:visible, input[name="code"]:visible'
APP = re.compile(r"check your chatgpt app|approve.*in the chatgpt app|check your phone for a notification", re.I)
EMAIL_OPTION = re.compile(
    r"^(email me a code|log in with a one-time code|send (?:me )?a one-time code|"
    r"use a one-time code|send code via email|continue with a one-time code)$", re.I)
VERIFICATION = 'iframe[src^="https://challenges.cloudflare.com/"]:visible, #challenge-running:visible'


def openai_login(url):
    return url.startswith(("https://auth.openai.com/", START_URL + "auth/"))


def email_verification(url):
    return openai_login(url) and urlsplit(url).path.rstrip("/") in (
        "/email-verification", "/log-in/email-verification", "/auth/email-verification")


class ChatGPTSession:
    def __init__(self, browser, collector):
        self.browser = browser
        self.collector = collector
        self.page = None
        self.running = False
        self.last = float("-inf")
        self.attempts = 0
        self.pending = False
        self.external = False
        self.submitted = False

    async def close(self):
        if self.page and not self.page.is_closed():
            await self.page.close()
        self.page = None
        self.pending = False

    async def connect(self, body):
        if self.running:
            return "busy"
        action = body.get("action")
        value = body.get("value", "")
        if not isinstance(value, str) or set(body) - {"action", "value"}:
            return "invalid"
        if action == "email":
            if len(value) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
                return "invalid"
            if time.monotonic() - self.last < 60:
                return "cooldown"
        elif action == "code":
            if not re.fullmatch("[0-9]{6}", value) or not self.pending or self.attempts >= 3:
                return "invalid"
        elif action != "check" or value:
            return "invalid"
        self.running = True
        self.submitted = False
        self.external = False
        try:
            result = await asyncio.wait_for(self.step(action, value), 45)
            if result == "connected":
                self.collector.state = "idle"
            if result not in ("code", "retry_code", "approval", "challenge"):
                await self.close()
            return result
        except Exception:
            await self.close()
            if self.external:
                return "federated"
            if action == "email":
                return "unconfirmed" if self.submitted else "email_failed"
            return "unavailable"
        finally:
            self.running = False

    def navigation(self, request):
        if request.is_navigation_request() and urlsplit(request.url).hostname in (
                "accounts.google.com", "appleid.apple.com", "login.microsoftonline.com", "login.live.com"):
            self.external = True

    async def step(self, action, value):
        if self.pending and time.monotonic() - self.last > 600:
            await self.close()
        if action == "email" or not self.pending:
            if action == "code":
                return "expired"
            await self.close()
            page = self.page = await self.browser.context.new_page()
            page.on("request", self.navigation)
            await page.goto(START_URL, wait_until="commit", timeout=22000)
            await page.locator(f"{ACCOUNT}, {LOGIN_BUTTON}").first.wait_for(timeout=15000)
            if not page.url.startswith(START_URL):
                return "unavailable"
            if await page.locator(ACCOUNT).count() and not await page.locator(LOGIN_BUTTON).count():
                return "connected"
            if action == "check":
                return "needs_sign_in"
            reject = page.get_by_role("button", name="Reject non-essential", exact=True)
            if await reject.count():
                await reject.first.click(timeout=3000)
            await page.locator(LOGIN_BUTTON).first.click(timeout=5000)
            email = page.locator(EMAIL).first
            await email.wait_for(timeout=10000)
            if not (page.url == START_URL or openai_login(page.url)):
                return "unavailable"
            await email.fill(value, timeout=3000)
            await page.get_by_role("button", name="Continue", exact=True).last.click(timeout=5000)
            self.submitted = True
            self.last, self.attempts = time.monotonic(), 0
        else:
            page = self.page
        if action == "code":
            if not email_verification(page.url) or not await page.locator(VERIFY).count():
                return "expired"
            self.attempts += 1
            await page.locator(VERIFY).first.fill(value, timeout=3000)
            button = page.get_by_role("button", name=re.compile(r"^(Continue|Verify)$", re.I))
            if openai_login(page.url) and await button.count() and await button.first.is_enabled():
                await button.first.click(timeout=4000)
        requested = False
        password_checks = 0
        verifying = False
        for _ in range(36):
            await asyncio.sleep(.5)
            if self.external:
                return "federated"
            if page.url.startswith(START_URL) and await page.locator(ACCOUNT).count() and not await page.locator(LOGIN_BUTTON).count():
                return "connected"
            if not openai_login(page.url):
                continue
            # Give the provider's embedded verification time to finish. Never
            # interact with the verification control or treat it as an email prompt.
            verifying = bool(await page.locator(VERIFICATION).count())
            if verifying:
                if action == "check":
                    break
                continue
            if await page.get_by_text(APP).first.is_visible():
                self.pending = True
                return "approval"
            if email_verification(page.url) and await page.locator(VERIFY).count() and action != "code":
                self.pending = True
                return "code"
            if action == "email" and not requested:
                alternative = page.get_by_text(EMAIL_OPTION)
                if await alternative.first.is_visible():
                    requested = True
                    await alternative.first.click(timeout=3000)
                elif await page.locator('input[type="password"]:visible').count():
                    # The email alternative can arrive after the password input.
                    password_checks += 1
                    if password_checks >= 6:
                        return "password"
                else:
                    password_checks = 0
        if verifying:
            # Keep the original sign-in page so a status check can observe a
            # delayed transition without submitting the user's address again.
            self.pending = True
            return "challenge"
        if action == "code" and self.attempts < 3 and email_verification(page.url) and await page.locator(VERIFY).count():
            return "retry_code"
        return "unconfirmed" if action == "email" else "unavailable"
