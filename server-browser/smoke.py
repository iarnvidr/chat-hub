"""Optional browser smoke test; skipped unless patchright and Chromium are installed.

Launches the real headless context with the proxy argument and loads a synthetic
data: page. Uses no network, account or chat content.
"""
import asyncio
import sys
import tempfile
from pathlib import Path

try:
    from patchright.async_api import async_playwright  # noqa: F401
except ImportError:
    print("skipped: patchright is not installed")
    sys.exit(0)

from browser import HeadlessBrowser
from perplexity import HOME, PerplexityBrowser


async def check_perplexity(root: Path) -> None:
    browser = PerplexityBrowser(root, 9)

    async def fixture(route):
        url = route.request.url
        if not url.startswith(HOME):
            return await route.abort()
        body = '<button aria-label="Account">User</button><textarea id="ask-input"></textarea>'
        if "/search/" in url:
            body += ('<div data-testid="user-query">First</div>'
                     '<div data-testid="answer"><div class="prose">Initial</div></div>')
        if url.endswith("/signed-out"):
            body += '<button>Sign in</button>'
        body += """<script>
        document.querySelector('textarea').addEventListener('keydown', event => {
            if (event.key !== 'Enter') return;
            event.preventDefault();
            history.replaceState(null, '', '/search/synthetic-thread');
            const q = document.createElement('p'), a = document.createElement('p');
            q.dataset.testid = 'user-query';
            a.dataset.testid = 'answer';
            q.innerText = event.target.value;
            a.innerText = 'Reply';
            document.body.append(q, a);
            setTimeout(() => a.innerText = 'Reply complete', 900);
        });
        </script>"""
        await route.fulfill(body=body, content_type="text/html")

    try:
        await browser.start()
        await browser.page.route("**/*", fixture)
        updates = []
        for slug, text, count in [(None, "First", 1), ("synthetic-thread", "Second", 2),
                                  ("synthetic-thread", None, 1)]:
            result = await asyncio.wait_for(browser.capture(slug, text, updates.append), 30)
            assert result["state"] == "done" and len(result["turns"]) == count
            if text:
                assert result["turns"][-1] == (text, "Reply complete")
        assert updates
        result = await browser.capture("signed-out", "blocked", updates.append)
        assert result["state"] == "needs_sign_in"
    finally:
        await browser.close()


async def main() -> None:
    with tempfile.TemporaryDirectory() as root:
        browser = HeadlessBrowser(Path(root), 9)  # port 9 (discard): nothing listens, nothing leaves
        try:
            await browser.start()
        except Exception as error:
            print("skipped: chromium unavailable:", type(error).__name__)
            return
        try:
            await browser.page.set_content("<title>synthetic</title><p>ok</p>")
            assert await browser.page.title() == "synthetic"
            print("ok: headless context launched with proxy and profile at", browser.profile.name)
        finally:
            await browser.close()
        await check_perplexity(Path(root) / "perplexity")


asyncio.run(main())
