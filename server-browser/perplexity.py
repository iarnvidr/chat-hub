"""Opt-in Perplexity web capture. Only normalized threads leave this profile."""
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
SIGN_IN_NAME = re.compile(r"^(sign in|log in)$", re.I)
EMAIL = 'input[type="email"]:visible'
CODE = ('input[autocomplete="one-time-code"]:visible, input[inputmode="numeric"]:visible, '
        'input[name="code"]:visible, input[data-input-otp]:visible')
ACCOUNT = ('[data-testid="user-menu"], [data-testid="account-menu"], '
           'button[aria-label*="account" i], button[aria-label*="profile" i], '
           'button:has(img[alt*="avatar" i]), a[href="/settings/account"], '
           'button:has(img[src*="avatar"]), a[href="/library"]')
STOP = 'button[aria-label*="stop" i]:visible, button[data-testid="stop-button"]:visible'


async def activity(page):
    """Only public progress labels. Never forward the page or search queries."""
    return await page.evaluate("""() => {
        const nodes = document.querySelectorAll('main [role="status"], main [aria-live], main [data-testid*="progress"], main [data-testid*="search-step"]');
        for (const node of Array.from(nodes).reverse()) {
            if (!node.getClientRects().length) continue;
            const label = (node.getAttribute('aria-label') || node.innerText || '').trim();
            if (/^Searching\\b/i.test(label)) return 'searching';
            if (/^Reading\\b/i.test(label)) return 'reading_sources';
            if (/^Writing\\b/i.test(label)) return 'writing';
        }
        return 'submitted';
    }""")


def target(slug):
    if slug is None:
        return HOME
    if not isinstance(slug, str) or not SLUG.fullmatch(slug) or ".." in slug:
        raise ValueError("Invalid thread")
    return HOME + "search/" + slug


def thread(url):
    parts = urlsplit(url)
    match = re.fullmatch(r"/(?:session|search)/([^/]+)/?", parts.path)
    if not match or not url.startswith(HOME):
        raise ValueError("Not a thread")
    slug = match[1]
    target(slug)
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


def sign_in_control(page):
    # The visible text lives in a nested span on the web home page.
    # Use the accessible name of the clickable control.
    button = page.get_by_role("button", name=SIGN_IN_NAME)
    return button.or_(page.get_by_role("link", name=SIGN_IN_NAME)).first


async def rendered(page, selectors):
    # Avoid counting both a turn container and the .prose element inside it.
    for selector in selectors:
        values = await page.locator(selector + ":visible").all_inner_texts()
        if values:
            return [value.strip() for value in values]
    return []


def matches_reply(saved, source, prior, text):
    """Bind the response to this submission even when prompts repeat."""
    turns = saved.get("turns") or []
    return (saved.get("slug") == source and len(turns) == prior + 1
            and bool(turns[-1][1]) and turns[-1][0].split() == text.split())


class PerplexityBrowser(HeadlessBrowser):
    library_page = None
    library_contexts = None

    async def options(self):
        from compose_options import available
        if not self.context:
            return {"state": "unavailable"}
        page = await self.context.new_page()
        try:
            await page.goto(HOME, wait_until="domcontentloaded", timeout=25000)
            editor = page.locator(COMPOSER).last
            await editor.wait_for(timeout=9000)
            if not page.url.startswith(HOME) or await sign_in_control(page).is_visible():
                return {"state": "needs_sign_in"}
            await page.locator(ACCOUNT).first.wait_for(timeout=6000)
            return await available(page, editor)
        finally:
            await page.close()

    async def history(self, body):
        from history import catalog, transcript
        # A separate tab shares the signed-in profile and proxy but cannot
        # navigate a live prompt or interrupt email verification.
        if not self.context:
            return {"state": "unavailable"}
        page = self.library_page
        if not page or page.is_closed():
            page = self.library_page = await self.context.new_page()
        if body == {"order": "newest", "offset": 0}:
            self.library_contexts = {}
            await page.goto(HOME, wait_until="domcontentloaded", timeout=25000)
            for _ in range(24):
                if await sign_in_control(page).is_visible():
                    return {"state": "needs_sign_in"}
                if await page.locator(ACCOUNT).first.is_visible() and await page.locator(COMPOSER).count():
                    break
                await asyncio.sleep(.5)
            else:
                return {"state": "unavailable"}
        if not page.url.startswith(HOME) or await sign_in_control(page).is_visible():
            return {"state": "needs_sign_in"}
        if set(body) == {"slug"}:
            return await transcript(page, body["slug"], (self.library_contexts or {}).get(body["slug"]))
        order, offset = body.get("order"), body.get("offset")
        if order not in ("newest", "oldest", "pinned") or type(offset) is not int or offset < 0:
            raise ValueError("Invalid history request")
        return await catalog(page, offset, order, self.library_contexts)

    async def _route(self, route, request):
        if allowed(request.url, request.resource_type, request.is_navigation_request()):
            await route.continue_()
        else:
            await route.abort("blockedbyclient")

    async def session_state(self):
        page = self.page
        if not page or not page.url.startswith(HOME):
            return "unavailable"
        if await page.locator(CODE).count():
            return "code"
        if await page.locator(EMAIL).count() or await sign_in_control(page).is_visible():
            return "needs_sign_in"
        if await page.locator(ACCOUNT).first.is_visible() and await page.locator(COMPOSER).count():
            return "connected"
        return "unavailable"

    async def connect(self, action, value):
        await self.start()
        page = self.page
        if action == "check" and await self.session_state() == "code":
            return "code"
        if action in ("check", "email"):
            await page.goto(HOME, wait_until="domcontentloaded", timeout=25000)
            for _ in range(20):
                state = await self.session_state()
                if state != "unavailable":
                    break
                await asyncio.sleep(.5)
            if action == "check" or state != "needs_sign_in":
                return state
            if not await page.locator(EMAIL).count():
                await sign_in_control(page).click(timeout=5000)
            await page.locator(EMAIL).first.wait_for(timeout=5000)
            if not page.url.startswith(HOME):
                return "unavailable"
            await page.locator(EMAIL).first.fill(value)
            await page.get_by_role("button", name=re.compile("^continue with email$", re.I)).click(timeout=5000)
        elif action == "code":
            if await self.session_state() != "code":
                return "needs_sign_in"
            fields = page.locator(CODE)
            if await fields.count() > 1:
                await fields.first.press_sequentially(value, delay=80)
            else:
                await fields.first.fill(value)
            submit = page.get_by_role("button", name=re.compile("^(verify|continue|submit|verify code)$", re.I))
            if await submit.count() and await submit.first.is_enabled():
                await submit.first.click(timeout=3000)
        else:
            raise ValueError("Invalid action")
        for _ in range(20):
            await asyncio.sleep(.5)
            state = await self.session_state()
            if state == "connected" or (action == "email" and state == "code"):
                return state
        return "retry_code" if state == "code" else "unavailable"

    async def capture(self, slug, text, update, options=None):
        from history import transcript
        def stage(name):
            update({"state": "waiting", "stage": name})

        stage("opening_thread" if slug else "opening")
        await self.start()
        page = self.page
        await page.goto(target(slug), wait_until="domcontentloaded", timeout=45000)
        stage("checking_session")
        if not page.url.startswith(HOME) or await sign_in_control(page).is_visible():
            return {"state": "needs_sign_in"}
        editor = page.locator(COMPOSER).last
        await editor.wait_for(state="visible", timeout=15000)
        # A guest can also see a working composer. Never submit to a session
        # that hasn't positively presented an account control.
        try:
            await page.locator(ACCOUNT).first.wait_for(state="visible", timeout=8000)
        except Exception:
            return {"state": "needs_sign_in"}
        if await sign_in_control(page).is_visible():
            return {"state": "needs_sign_in"}
        if not page.url.startswith(HOME) or (slug and thread(page.url) != slug):
            raise ValueError("Unexpected destination")
        # Prefer provider test ids. Never collect the entire page or sidebar.
        if slug:
            stage("reading_thread")
            await page.locator(", ".join(ANSWERS)).first.wait_for(state="visible", timeout=15000)
        before = await rendered(page, ANSWERS)
        structured = None
        if slug:
            try:
                structured = await transcript(page, slug, (self.library_contexts or {}).get(slug))
            except Exception:
                # Some web versions expose only the rendered conversation.
                if len(await rendered(page, QUESTIONS)) != len(before):
                    raise ValueError("Incomplete thread before sending") from None
            if structured and text is None:
                return structured
        if text is not None:
            if not slug and urlsplit(page.url).path != "/":
                raise ValueError("Unexpected new chat destination")
            if slug and not before:
                raise ValueError("Incomplete thread before sending")
            if options is not None:
                from compose_options import configure, attach
                stage("configuring")
                try:
                    await configure(page, editor, options)
                    if not page.url.startswith(HOME) or urlsplit(page.url).path != "/":
                        raise ValueError("Unexpected destination")
                except Exception:
                    return {"state": "options_unavailable"}
                if options["files"]:
                    stage("uploading")
                    try:
                        await editor.fill(text)
                        await attach(page, editor, options["files"])
                    except Exception:
                        return {"state": "upload_failed"}
            stage("sending")
            if not options or not options["files"]:
                await editor.fill(text)
            await editor.press("Enter")
            stage("submitted")
        return await self._receive(page, slug, text, before, structured, update)

    async def _receive(self, page, slug, text, before, structured, update):
        # Completion is independent of the DOM. A stale stop button, delayed
        # navigation or a virtualized answer must not mask a saved reply.
        from history import transcript
        prior = len(structured["turns"]) if structured else (len(before) if slug else 0)
        latest = None

        def publish(event):
            nonlocal latest
            if latest and latest["state"] == "streaming" and event["state"] == "waiting":
                return
            if event != latest:
                latest = event
                update(event)

        observer = asyncio.create_task(self._observe(page, text, before, publish))
        allow_rendered = not structured
        try:
            while True:
                done, _ = await asyncio.wait({observer}, timeout=3)
                if done:
                    return observer.result()
                if not page.url.startswith(HOME):
                    raise ValueError("Unexpected destination")
                source = slug
                if page.url.startswith((HOME + "search/", HOME + "session/")):
                    address = thread(page.url)
                    if slug and slug != address:
                        raise ValueError("Wrong thread")
                    source = address
                if not source:
                    continue
                # Use the same signed-in, proxied browser. Prefer the library
                # tab so a redirect in the foreground cannot cancel this read.
                reader = self.library_page
                if not reader or reader.is_closed() or not reader.url.startswith(HOME):
                    reader = page
                try:
                    saved = await transcript(reader, source, (self.library_contexts or {}).get(source))
                except Exception:
                    if allow_rendered and page.url.startswith((HOME + "search/", HOME + "session/")):
                        fallback = await self._rendered_result(page, source, text, before)
                        if fallback:
                            return fallback
                    continue
                allow_rendered = False
                if text is None:
                    return saved
                if not matches_reply(saved, source, prior, text):
                    continue
                answer = saved["turns"][-1][1]
                if saved["reply_complete"]:
                    return saved
                publish({"state": "streaming", "stage": "writing", "answer": answer})
        finally:
            observer.cancel()
            await asyncio.gather(observer, return_exceptions=True)

    async def _observe(self, page, text, before, update):
        previous, changed = None, time.monotonic()
        last_activity = 0
        while True:
            await asyncio.sleep(.3)
            if not page.url.startswith(HOME):
                raise ValueError("Unexpected destination")
            if await sign_in_control(page).is_visible():
                return {"state": "needs_sign_in"}
            replies = await rendered(page, ANSWERS)
            unchanged = (text is not None and before and replies and len(replies) <= len(before)
                         and replies[-1] == before[-1])
            if not replies or not replies[-1] or unchanged:
                if text is not None and previous is None and time.monotonic() - last_activity >= 1:
                    last_activity = time.monotonic()
                    try:
                        update({"state": "waiting", "stage": await activity(page)})
                    except Exception:
                        # The provider can navigate while we read a transient label.
                        # A missing progress indicator must not abort capture.
                        pass
                continue
            if len(replies) > 256 or sum(map(len, replies)) > 2_000_000:
                raise ValueError("Thread too large")
            if previous != replies:
                previous, changed = replies, time.monotonic()
                update({"state": "streaming", "stage": "writing", "answer": replies[-1]})
            elif time.monotonic() - changed >= 2:
                update({"state": "streaming", "stage": "confirming", "answer": replies[-1]})

    async def _rendered_result(self, page, source, text, before):
        if await page.locator(STOP).count():
            return None
        replies = await rendered(page, ANSWERS)
        if not replies or (text and len(replies) != len(before) + 1):
            return None
        await asyncio.sleep(3)
        if (thread(page.url) != source or await page.locator(STOP).count()
                or replies != await rendered(page, ANSWERS) or await sign_in_control(page).is_visible()):
            return None
        prompts = await rendered(page, QUESTIONS)
        if len(replies) == 1 and not prompts and text:
            prompts = [text]
        if len(prompts) != len(replies) or not all(prompts) or not all(replies):
            return None
        if text and prompts[-1].split() != text.split():
            raise ValueError("Wrong prompt")
        return {"state": "done", "slug": source, "turns": list(zip(prompts, replies))}


class PerplexityJobs:
    """One bounded, short-lived, authenticated result. No transcript in /status."""
    def __init__(self, browser):
        self.browser = browser
        self.job = self.task = self.result = None
        self.connecting = False
        self.last_email = float("-inf")
        self.options_lock = asyncio.Lock()
        self.menu = None
        self.menu_time = float("-inf")

    async def options(self):
        async with self.options_lock:
            if self.menu and time.monotonic() - self.menu_time < 600:
                return self.menu
            try:
                result = await asyncio.wait_for(self.browser.options(), 50)
                if result.get("state") == "ready":
                    self.menu, self.menu_time = result, time.monotonic()
                return result
            except Exception:
                return {"state": "unavailable"}

    async def connect(self, body):
        if self.connecting or (self.task and not self.task.done()):
            return "busy"
        action, value = body.get("action"), body.get("value", "")
        if not isinstance(value, str) or action not in ("email", "code", "check"):
            return "invalid"
        if action == "email":
            if len(value) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
                return "invalid"
            if time.monotonic() - self.last_email < 60:
                return "cooldown"
            self.last_email = time.monotonic()
        if action == "code" and not re.fullmatch("[0-9]{4,10}", value):
            return "invalid"
        self.connecting = True
        try:
            result = await asyncio.wait_for(self.browser.connect(action, value), 50)
            if action != "check" or result != "connected":
                self.menu = None
            return result
        except Exception:
            return "unavailable"
        finally:
            self.connecting = False

    def submit(self, job, slug, text, options=None):
        if self.connecting or (self.task and not self.task.done()):
            return False
        self.job, self.result = job, {"state": "waiting"}
        self.task = asyncio.create_task(self._run(job, slug, text, options))
        return True

    async def _run(self, job, slug, text, options):
        try:
            kwargs = {"options": options} if options else {}
            timeout = 900 if options and options["mode"] != "search" else 240
            self.result = await asyncio.wait_for(self.browser.capture(
                slug, text, lambda result: setattr(self, "result", result), **kwargs), timeout)
            if self.result["state"] == "options_unavailable" or options and options["model"]:
                self.menu = None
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
