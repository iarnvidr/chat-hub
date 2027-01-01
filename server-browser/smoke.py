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
        if url == HOME and check_login:
            return await route.fulfill(content_type="text/html", body="""<button id="login"
                onclick="document.querySelector('form').hidden=false"><span>Sign In</span></button>
                <form hidden onsubmit="return false"><input type="email">
                <button onclick="document.querySelector('#code').hidden=false">Continue with email</button>
                <input id="code" autocomplete="one-time-code" hidden
                  oninput="document.body.innerHTML='<button data-testid=user-menu>Owner</button><textarea id=ask-input></textarea>'">
                </form>""")
        if "/search/" in url:
            body += ('<div data-testid="user-query">First</div>'
                     '<div data-testid="answer"><div class="prose">Initial</div></div>')
        if url.endswith("/signed-out"):
            body += '<button>Sign in</button>'
        body += """<script>
        document.querySelector('textarea').addEventListener('keydown', event => {
            if (event.key !== 'Enter') return;
            event.preventDefault();
            history.replaceState(null, '', '/session/synthetic-thread');
            const q = document.createElement('p'), a = document.createElement('p');
            q.dataset.testid = 'user-query';
            a.dataset.testid = 'answer';
            q.innerText = event.target.value;
            const progress = document.createElement('main');
            progress.innerHTML = '<div role="status">Searching for a fixture</div>';
            document.body.append(q, progress);
            setTimeout(() => {
                progress.remove();
                a.innerText = 'Reply';
                document.body.append(a);
            }, 1200);
            setTimeout(() => a.innerText = 'Reply complete', 2200);
        });
        </script>"""
        await route.fulfill(body=body, content_type="text/html")

    try:
        await browser.start()
        await browser.page.route("**/*", fixture)
        check_login = True
        assert await browser.connect("check", "") == "needs_sign_in"
        assert await browser.connect("email", "owner@example.test") == "code"
        assert await browser.connect("code", "123456") == "connected"
        check_login = False
        updates = []
        for slug, text, count in [(None, "First", 1), ("synthetic-thread", "Second", 2),
                                  ("synthetic-thread", None, 1)]:
            result = await asyncio.wait_for(browser.capture(slug, text, updates.append), 30)
            assert result["state"] == "done" and len(result["turns"]) == count
            if text:
                assert result["turns"][-1] == (text, "Reply complete")
        stages = {event.get("stage") for event in updates}
        assert {"opening", "opening_thread", "reading_thread", "submitted",
                "searching", "writing", "confirming"} <= stages
        assert all("fixture" not in str(event) for event in updates)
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
