"""Discover the signed-in library in a separate tab and navigate exact thread URLs.

Only IDs and revisions from the provider's own listings leave this module.
A visit is never a save acknowledgement. The web process checks the journalled
proxy writer's committed detail snapshots before counting saved chats.
"""
import asyncio
from datetime import datetime
import math
import re
from urllib.parse import parse_qs, urlsplit

from browser import ACCOUNT, LOGIN_BUTTON
from policy import CONVERSATION_ID, START_URL, prompt_target_url, signed_out_url


def revision(value):
    try:
        if isinstance(value, str) and "T" in value:
            value = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        number = float(value)
        if math.isfinite(number) and number > 0:
            return number / 1000 if number > 1e12 else number
    except (TypeError, ValueError, OverflowError):
        pass
    return None


class Inventory:
    def __init__(self):
        self.items = {}
        self.groups = {}
        self.totals = {}
        self.limited = False

    def add(self, source, updated=None, group=None):
        if not isinstance(source, str) or not CONVERSATION_ID.fullmatch(source):
            return
        value = revision(updated)
        if source not in self.items or value and value > (self.items[source] or 0):
            self.items[source] = value
        if group:
            self.groups.setdefault(group, set()).add(source)

    def listing(self, group, data):
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return
        total = data.get("total")
        if type(total) is int and total >= 0:
            self.totals[group] = max(total, self.totals.get(group, 0))
        for item in data["items"]:
            if isinstance(item, dict):
                self.add(item.get("id"), item.get("update_time"), group)

    def covered(self, group):
        return group in self.totals and len(self.groups.get(group, ())) >= self.totals[group]

    async def observe(self, response):
        if not response.url.startswith(START_URL):
            return
        url = urlsplit(response.url)
        if url.path != "/backend-api/conversations":
            return
        if response.status == 429:
            self.limited = True
        if not response.ok:
            return
        group = "archived" if parse_qs(url.query).get("is_archived", [""])[0] in ("true", "1") else "active"
        try:
            self.listing(group, await response.json())
        except Exception:
            pass


async def collect_links(page, inv, group):
    # Collect visible links before every scroll since the list can be virtualized.
    idle = 0
    projects = set()
    for _ in range(2500):
        before = len(inv.items)
        links = await page.locator('a[href*="/c/"], a[href$="/project"]').evaluate_all(
            "links => links.filter(a => a.origin === location.origin).map(a => a.pathname)")
        for path in links:
            if re.fullmatch(r"/g/g-p-[a-zA-Z0-9_-]+/project", path):
                projects.add(path)
            if re.fullmatch(r"(?:/g/[^/]+)?/c/[^/]+", path):
                inv.add(path.rsplit("/", 1)[-1])
        if inv.limited or inv.covered(group):
            break
        selector = {"active": "nav", "archived": '[role="dialog"]'}.get(group, "main")
        moved = await page.evaluate("""selector => {
            const scope = [...document.querySelectorAll(selector)].at(-1);
            if (!scope) return false;
            let el = scope.querySelector('a[href*="/c/"]') || scope;
            for (; el; el=el.parentElement) {
                if (el.scrollHeight > el.clientHeight + 1 &&
                    /auto|scroll/.test(getComputedStyle(el).overflowY)) break;
            }
            if (!el) el = [...scope.querySelectorAll('*')].find(e =>
                e.scrollHeight > e.clientHeight+1 && /auto|scroll/.test(getComputedStyle(e).overflowY));
            if (!el) return false;
            const y = el.scrollTop;
            el.scrollTop += Math.max(100, el.clientHeight * 0.85);
            return el.scrollTop !== y;
        }""", selector)
        idle = idle + 1 if not moved and len(inv.items) == before else 0
        if idle >= 5:
            break
        await asyncio.sleep(.2 if moved else 1)
    return projects


class ChatGPTLibrary:
    def __init__(self, browser, collector):
        self.browser, self.collector = browser, collector
        self.page = self.task = None
        self.state = "starting"
        self.inventory = Inventory()
        self.rows = []
        self.complete = False
        self.lock = asyncio.Lock()

    def change(self, state):
        self.state = state
        self.collector.state = "idle" if state == "ready" else state
        return {"state": state}

    async def scan(self):
        try:
            await asyncio.wait_for(self.discover(), 1800)
        except Exception:
            self.change("unavailable")

    async def discover(self):
        if self.page and not self.page.is_closed():
            await self.page.close()
        page = self.page = await self.browser.context.new_page()
        inv = self.inventory
        page.on("response", inv.observe)
        await page.goto(START_URL, wait_until="domcontentloaded", timeout=35000)
        await page.locator(f"{ACCOUNT}, {LOGIN_BUTTON}").first.wait_for(timeout=20000)
        if signed_out_url(page.url) or await page.locator(LOGIN_BUTTON).count():
            return self.change("needs_sign_in")
        if not page.url.startswith(START_URL) or not await page.locator(ACCOUNT).count():
            return self.change("unavailable")
        await asyncio.sleep(2)
        projects = await collect_links(page, inv, "active")
        for path in sorted(projects):
            if inv.limited:
                break
            await page.goto(START_URL.rstrip("/") + path, wait_until="domcontentloaded", timeout=35000)
            await asyncio.sleep(1)
            await collect_links(page, inv, path)
        if not inv.limited:
            await self.archived(page, inv)
        if inv.limited:
            return self.change("rate_limited")
        self.rows = [{"id": key, "updated": value} for key, value in inv.items.items()]
        self.complete = inv.covered("active") and inv.covered("archived")
        self.change("ready")

    async def archived(self, page, inv):
        # Only the read-only library view. Never invoke archive or delete actions.
        try:
            await page.goto(START_URL + "#settings/DataControls", wait_until="domcontentloaded", timeout=25000)
            label = page.get_by_text("Archived chats", exact=True).first
            await label.wait_for(timeout=6000)
            row = label.locator('xpath=ancestor::*[.//button[normalize-space(.)="Manage"]][1]')
            await row.get_by_role("button", name="Manage", exact=True).click(timeout=4000)
            await asyncio.sleep(2)
            await collect_links(page, inv, "archived")
        except Exception:
            # Unknown archive coverage is explicitly reported as incomplete.
            pass

    async def visit(self, source):
        if not isinstance(source, str) or source not in self.inventory.items or self.state != "ready":
            raise ValueError("Unknown conversation")
        page = self.page
        await asyncio.sleep(1)
        def detail(resp):
            return (resp.url.startswith(START_URL) and
                    urlsplit(resp.url).path == "/backend-api/conversation/" + source)
        async with page.expect_response(detail, timeout=36000) as event:
            await page.goto(prompt_target_url(source), wait_until="domcontentloaded", timeout=30000)
        response = await event.value
        if response.status == 429:
            return self.change("rate_limited")
        if response.status == 401 or signed_out_url(page.url) or await page.locator(LOGIN_BUTTON).count():
            return self.change("needs_sign_in")
        if not response.ok or await response.finished():
            return {"state": "unavailable"}
        return {"state": "visited"}

    async def command(self, data):
        if not isinstance(data, dict) or len(data) != 1:
            raise ValueError("Invalid history command")
        async with self.lock:
            if data.get("scan") is True:
                if not self.browser.context:
                    return {"state": "unavailable"}
                if not self.task or self.task.done():
                    self.inventory = Inventory()
                    self.rows = []
                    self.complete = False
                    self.change("listing")
                    self.task = asyncio.create_task(self.scan())
                return {"state": "listing"}
            if "visit" in data:
                return await self.visit(data["visit"])
            offset = data.get("offset")
            if type(offset) is not int or offset < 0:
                raise ValueError("Invalid offset")
            return {"state": self.state, "discovered": len(self.inventory.items),
                    "items": self.rows[offset:offset+200], "more": offset+200 < len(self.rows),
                    "complete": self.complete}

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
