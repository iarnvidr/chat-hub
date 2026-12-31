"""Opt-in Perplexity web capture. Only the rendered thread leaves this profile."""
import asyncio
import re
import time
from urllib.parse import urlsplit

from browser import HeadlessBrowser
from policy import BLOCKED_RESOURCE_TYPES, MEDIA_SUFFIXES, parsed_https

HOME = "https://www.perplexity.ai/"
SLUG = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,199}")
COMPOSER = '#ask-input:visible, textarea[placeholder*="Ask" i]:visible, [contenteditable="true"][role="textbox"]:visible'
QUESTIONS = ('[data-testid="user-query"]', '[data-testid="query"]', '.group\\/query .select-text')
ANSWERS = ('[data-testid="answer"]', '.prose')
SIGNED_OUT = 'button:text-is("Sign in"), a:text-is("Sign in"), button:text-is("Log in"), a:text-is("Log in")'
ACCOUNT = ('[data-testid="user-menu"], [data-testid="account-menu"], '
           'button[aria-label*="account" i], button[aria-label*="profile" i], '
           'button:has(img[alt*="avatar" i]), a[href="/settings/account"]')
STOP = 'button[aria-label*="stop" i]:visible, button[data-testid="stop-button"]:visible'


def target(slug):
    if slug is None:
        return HOME
    if not isinstance(slug, str) or not SLUG.fullmatch(slug) or ".." in slug:
        raise ValueError("Invalid thread")
    return HOME + "search/" + slug


def thread(url):
    parts = urlsplit(url)
    slug = parts.path.removeprefix("/search/").rstrip("/")
    if not slug or not url.startswith(HOME + "search/"):
        raise ValueError("Not a thread")
    if target(slug) != HOME.rstrip("/") + parts.path.rstrip("/"):
        raise ValueError("Invalid thread")
    return slug


def allowed(url, kind, navigation):
    try:
        parts = parsed_https(url)
    except ValueError:
        return False
    if navigation:
        return parts.hostname == "www.perplexity.ai"
    if kind in BLOCKED_RESOURCE_TYPES or parts.path.lower().endswith(MEDIA_SUFFIXES):
        return False
    host = parts.hostname or ""
    return host in {"perplexity.ai", "challenges.cloudflare.com"} or host.endswith(".perplexity.ai")


async def rendered(page, selectors):
    # Avoid counting both a turn container and the .prose element inside it.
    for selector in selectors:
        values = await page.locator(selector + ":visible").all_inner_texts()
        if values:
            return [value.strip() for value in values]
    return []


class PerplexityBrowser(HeadlessBrowser):
    async def _route(self, route, request):
        if allowed(request.url, request.resource_type, request.is_navigation_request()):
            await route.continue_()
        else:
            await route.abort("blockedbyclient")

    async def capture(self, slug, text, update):
        await self.start()
        page = self.page
        await page.goto(target(slug), wait_until="domcontentloaded", timeout=45000)
        if not page.url.startswith(HOME) or await page.locator(SIGNED_OUT).first.is_visible():
            return {"state": "needs_sign_in"}
        editor = page.locator(COMPOSER).last
        await editor.wait_for(state="visible", timeout=15000)
        # A guest can also see a working composer. Never submit to a session
        # that hasn't positively presented an account control.
        try:
            await page.locator(ACCOUNT).first.wait_for(state="visible", timeout=8000)
        except Exception:
            return {"state": "needs_sign_in"}
        if await page.locator(SIGNED_OUT).first.is_visible():
            return {"state": "needs_sign_in"}
        if not page.url.startswith(HOME) or (slug and thread(page.url) != slug):
            raise ValueError("Unexpected destination")
        # Prefer provider test ids. Never collect the entire page or sidebar.
        if slug:
            await page.locator(", ".join(ANSWERS)).first.wait_for(state="visible", timeout=15000)
        before = await rendered(page, ANSWERS)
        if text is not None:
            if not slug and urlsplit(page.url).path != "/":
                raise ValueError("Unexpected new chat destination")
            if slug and (not before or len(await rendered(page, QUESTIONS)) != len(before)):
                raise ValueError("Incomplete thread before sending")
            await editor.fill(text)
            await editor.press("Enter")
        previous, changed = None, time.monotonic()
        while True:
            await asyncio.sleep(.5)
            if not page.url.startswith(HOME):
                raise ValueError("Unexpected destination")
            if await page.locator(SIGNED_OUT).first.is_visible():
                return {"state": "needs_sign_in"}
            replies = await rendered(page, ANSWERS)
            if not replies or not replies[-1] or (text is not None and len(replies) <= len(before)):
                continue
            if len(replies) > 256 or sum(map(len, replies)) > 500_000:
                raise ValueError("Thread too large")
            if previous != replies:
                previous, changed = replies, time.monotonic()
                update({"state": "streaming", "answer": replies[-1]})
            if time.monotonic() - changed < 3 or await page.locator(STOP).count():
                continue
            source = thread(page.url)
            if slug and slug != source:
                raise ValueError("Wrong thread")
            if text and len(replies) != len(before) + 1:
                raise ValueError("Unexpected number of replies")
            prompts = await rendered(page, QUESTIONS)
            if len(replies) == 1 and not prompts and text:
                prompts = [text]
            if len(prompts) != len(replies) or not all(prompts) or not all(replies):
                raise ValueError("Incomplete thread")
            if text and prompts[-1].split() != text.split():
                raise ValueError("Wrong prompt")
            return {"state": "done", "slug": source, "turns": list(zip(prompts, replies))}


class PerplexityJobs:
    """One bounded, short-lived, authenticated result. No transcript in /status."""
    def __init__(self, browser):
        self.browser = browser
        self.job = self.task = self.result = None

    def submit(self, job, slug, text):
        if self.task and not self.task.done():
            return False
        self.job, self.result = job, {"state": "waiting"}
        self.task = asyncio.create_task(self._run(job, slug, text))
        return True

    async def _run(self, job, slug, text):
        try:
            self.result = await asyncio.wait_for(self.browser.capture(
                slug, text, lambda result: setattr(self, "result", result)), 180)
        except Exception:
            self.result = {"state": "error"}
        asyncio.get_running_loop().call_later(30, self._expire, job)

    def _expire(self, job):
        if self.job == job:
            self.job = self.result = None

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await self.browser.close()
