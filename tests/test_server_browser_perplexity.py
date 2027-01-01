"""Synthetic-only tests for the owner browser. No provider traffic."""
import asyncio
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server-browser"))
from main import status_server
from perplexity import HOME, PerplexityBrowser, PerplexityJobs, allowed, matches_reply, target, thread
from history import catalog, transcript
from compose_options import UPLOAD, attach, parse_options, upload_request


class Library(unittest.IsolatedAsyncioTestCase):
    url = HOME

    async def evaluate(self, script, args):
        self.calls.append(args)
        return [200, self.pages.pop(0)]

    def test_followup_must_match_thread_turn_count_and_prompt(self):
        data = {"slug": "thread", "turns": [("first", "a"), ("next", "b")]}
        self.assertTrue(matches_reply(data, "thread", 1, " next "))
        self.assertFalse(matches_reply(data, "another", 1, "next"))
        self.assertFalse(matches_reply(data, "thread", 2, "next"))
        self.assertFalse(matches_reply(data, "thread", 1, "different"))
        data["turns"][-1] = ("next", None)
        self.assertFalse(matches_reply(data, "thread", 1, "next"))

    async def test_saved_reply_wins_even_if_the_page_never_finishes_rendering(self):
        from unittest.mock import patch
        cancelled = asyncio.Event()

        class StalePage(PerplexityBrowser):
            async def _observe(self, page, text, before, update):
                try:
                    update({"state": "streaming", "answer": "rendered fragment"})
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

        page = self
        page.url = HOME + "session/thread"
        self.calls = []
        def entry(n, status, reply):
            return dict(backend_uuid=str(n), thread_url_slug="thread", status=status,
                        query_str=f"Query {n}", blocks=[dict(intended_usage="ask_text",
                                                           markdown_block=dict(answer=reply))])
        first = entry(1, "COMPLETED", "prior")
        self.pages = [dict(entries=[first]),
                      dict(entries=[first, entry(2, "PENDING", "partial")]),
                      dict(entries=[first, entry(2, "COMPLETED", "full answer")])]
        import tempfile
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        browser = StalePage(Path(root.name), 9)
        updates = []
        wait = asyncio.wait
        async def fast_wait(tasks, timeout):
            return await wait(tasks, timeout=.01)
        with patch("perplexity.asyncio.wait", fast_wait):
            result = await asyncio.wait_for(browser._receive(page, "thread", "Query 2", ["prior"],
                                            {"turns":[("Query 1", "prior")]}, updates.append), 2)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(len(self.calls), 3)
        self.assertTrue(all(body is None for path, body in self.calls))
        self.assertEqual(result["turns"][-1], ("Query 2", "full answer"))
        self.assertEqual([u["answer"] for u in updates], ["rendered fragment", "partial"])

    async def test_history_keeps_only_the_transcript_in_chronological_order(self):
        self.calls = []
        def entry(n):
            return dict(backend_uuid=str(n), thread_url_slug="thread", query_str=f"Query {n}",
                        entry_created_datetime=f"2025-01-0{n}T12:00:00Z",
                        read_write_token="never forward", blocks=[
                            dict(intended_usage="ask_text_0_markdown", markdown_block=dict(answer="section")),
                            dict(intended_usage="ask_text", markdown_block=dict(answer=f"Answer {n}"))])
        self.pages = [dict(entries=[entry(2)], has_next_page=True, next_cursor="a+b/c="),
                      dict(entries=[entry(1)])]
        result = await transcript(self, "thread")
        self.assertTrue(self.calls[-1][0].endswith("&cursor=a%2Bb%2Fc%3D"))
        self.assertNotIn("offset=", self.calls[-1][0])
        self.assertEqual(result["turns"], [("Query 1", "Answer 1"), ("Query 2", "Answer 2")])
        self.assertNotIn("never forward", json.dumps(result))
        self.pages = [dict(entries=[entry(1), entry(1)])]
        with self.assertRaises(ValueError):
            await transcript(self, "thread")
        self.pages = [dict(entries=[entry(1)])]
        with self.assertRaises(ValueError):
            await transcript(self, "different")

    async def test_old_slug_needs_the_library_identity_and_distinct_pages(self):
        self.calls = []
        entry = dict(backend_uuid="id", thread_url_slug="old", context_uuid="stable",
                     query_str="A question", blocks=[], status="FAILED")
        self.pages = [dict(entries=[entry])]
        with self.assertRaises(ValueError):
            await transcript(self, "new", "another")
        self.pages = [dict(entries=[entry])]
        result = await transcript(self, "new", "stable")
        self.assertEqual(result["slug"], "new")
        self.assertEqual(result["turns"], [("A question", None)])
        self.pages = [dict(entries=[entry], has_next_page=True)]
        with self.assertRaisesRegex(ValueError, "cursor"):
            await transcript(self, "new", "stable")
        self.pages = [dict(entries=[dict(entry, status="PENDING")])]
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            await transcript(self, "new", "stable")

    async def test_long_transcript_uses_bounded_utf8_size(self):
        self.calls = []
        def thread_page(text):
            return dict(entries=[dict(backend_uuid="id", thread_url_slug="large", query_str="Q",
                                      blocks=[dict(intended_usage="ask_text", markdown_block=dict(answer=text))])])
        self.pages = [thread_page("é" * 550_000), thread_page("é" * 1_000_000)]
        self.assertEqual(len((await transcript(self, "large"))["turns"][0][1]), 550_000)
        with self.assertRaisesRegex(ValueError, "too large"):
            await transcript(self, "large")

    async def test_private_catalog_and_origin(self):
        self.calls = []
        self.pages = [[dict(slug="thread", read_write_token="private", query_count=2)]]
        self.assertEqual(await catalog(self, 50, "oldest"),
                         {"items": [{"slug": "thread", "count": 2, "revision": None}]})
        self.assertTrue(self.calls[0][1]["ascending"])
        self.assertEqual(self.calls[0][1]["offset"], 50)
        self.url = "https://example.test/"
        with self.assertRaises(ValueError):
            await catalog(self, 0, "newest")
        self.assertEqual(len(self.calls), 1)


class Policy(unittest.TestCase):
    def test_only_upload_posts_to_the_exact_endpoint(self):
        from unittest.mock import Mock
        req = Mock(url=UPLOAD, method="POST", resource_type="fetch")
        req.is_navigation_request.return_value = False
        self.assertTrue(upload_request(req))
        self.assertFalse(allowed(UPLOAD, "fetch", False))
        req.is_navigation_request.return_value = True
        self.assertFalse(upload_request(req))
        req.is_navigation_request.return_value = False
        req.method = "GET"
        self.assertFalse(upload_request(req))
        req.method = "POST"
        for req.url in (UPLOAD.replace("https:", "http:"), UPLOAD[:-1]+".example.org/", HOME):
            self.assertFalse(upload_request(req))

    def test_explicit_new_chat_choices_and_bounded_files(self):
        opts = {"mode": "search", "model": "Test 3.1", "files": [{"name": "a.txt", "data": "YWJj"}]}
        upload = parse_options(opts, None, "test")["files"][0]
        self.assertEqual(upload, {"name": "a.txt", "mimeType": "text/plain", "buffer": b"abc"})
        self.assertIsNone(parse_options(None, "existing", "follow-up"))
        with self.assertRaises(ValueError):
            parse_options(opts, "existing", "follow-up")
        for bad in [{"mode": "research"}, {"mode": "unknown"}, {"files": opts["files"] * 2},
                    {"files": [{"name": "../x.pdf", "data": "Zm9v"}]},
                    {"files": [{"name": "x.pdf", "data": "?"}]},
                    {"files": [{"name": "x.js", "data": "YWJj"}]}, {"model": "x\ny"}]:
            with self.assertRaises(ValueError):
                parse_options({**opts, **bad}, None, "test")

    def test_strict_thread_destination(self):
        for bad in ["..", ".hidden", "a..b", "foo/", "x?y", "x%2fy", "x#f", "https://example.test", 3]:
            with self.assertRaises(ValueError):
                target(bad)
        self.assertEqual(target(None), HOME)
        self.assertEqual(thread(target("synthetic-q_3.4") + "?ignored"), "synthetic-q_3.4")
        self.assertEqual(thread(HOME + "session/redirected-1?ignored"), "redirected-1")
        for bad in [HOME + "session/../", HOME + "session/a/b", "https://example.test/session/x"]:
            with self.assertRaises(ValueError):
                thread(bad)
        self.assertTrue(allowed(HOME, "document", True))
        self.assertTrue(allowed("https://cdn.perplexity.ai/x.js", "script", False))
        for bad in ["https://www.perplexity.ai.evil.test/", "http://www.perplexity.ai/",
                    "https://www.perplexity.ai:9000/", "https://chatgpt.com/", "https://127.0.0.1/"]:
            self.assertFalse(allowed(bad, "document", True))
            self.assertFalse(allowed(bad, "script", False))
        self.assertFalse(allowed("https://cdn.perplexity.ai/", "document", True))


class Fake:
    def __init__(self):
        self.release = asyncio.Event()
        self.calls = []

    async def capture(self, slug, text, update):
        self.calls.append((slug, text))
        update({"state": "streaming", "answer": "synthetic answer"})
        await self.release.wait()
        return {"state": "done", "slug": slug, "turns": [[text, "synthetic answer"]]}

    def status(self):
        return {"state": "idle"}

    async def connect(self, action, value):
        return {"email": "code", "code": "connected", "check": "needs_sign_in"}[action]

    async def close(self):
        pass


class FileTransfer(unittest.IsolatedAsyncioTestCase):
    async def test_names_and_enabled_submit_do_not_prove_upload(self):
        from unittest.mock import AsyncMock, Mock, patch
        page, editor = Mock(), Mock()
        page.route = AsyncMock()
        page.unroute = AsyncMock()
        page.evaluate = AsyncMock(return_value=True)
        area = editor.locator.return_value
        area.locator.return_value.count = AsyncMock(return_value=0)
        area.get_by_role.return_value.is_enabled = AsyncMock(return_value=True)
        field = page.locator.return_value

        async def send(files, timeout):
            received = page.on.call_args.args[1]
            for ok in outcomes:
                req = Mock(url=UPLOAD, method="POST", resource_type="xhr")
                req.is_navigation_request.return_value = False
                received(Mock(ok=ok, request=req))

        field.set_input_files = AsyncMock(side_effect=send)
        files = [{"name": "a.pdf"}, {"name": "b.csv"}]
        with patch("compose_options.asyncio.sleep", new=AsyncMock()):
            outcomes = [True, False]
            with self.assertRaises(ValueError):
                await attach(page, editor, files)
            page.unroute.assert_awaited_once()
            page.remove_listener.assert_called_once()
            outcomes = [True, True]
            await attach(page, editor, files)
            self.assertEqual(page.unroute.await_count, 2)


class Sidecar(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.browser = Fake()
        self.jobs = PerplexityJobs(self.browser)
        self.server = await status_server(self.browser, "127.0.0.1", 0,
                                          secret="synthetic-secret", perplexity=self.jobs)
        self.path = "/perplexity/" + "a" * 64

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        await self.jobs.stop()

    async def call(self, body=None, secret="synthetic-secret", path=None):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.server.sockets[0].getsockname()[1])
        method = "POST" if body else "GET"
        data = json.dumps(body).encode() if body else b""
        writer.write((f"{method} {path or self.path} HTTP/1.1\r\nAuthorization: Bearer {secret}\r\n"
                      f"Content-Length: {len(data)}\r\n\r\n").encode() + data)
        await writer.drain()
        head, data = (await reader.read()).split(b"\r\n\r\n")
        writer.close()
        await writer.wait_closed()
        return int(head.split()[1]), json.loads(data)

    async def test_options_are_private_cached_and_never_submit(self):
        from unittest.mock import AsyncMock
        endpoint = "/perplexity/options"
        menu = {"state": "ready", "models": ["Test"], "files": True, "modes": []}
        self.browser.options = AsyncMock(return_value=menu)
        self.assertEqual((await self.call(secret="wrong", path=endpoint))[0], 401)
        self.browser.options.assert_not_called()
        for _ in range(2):
            self.assertEqual(await self.call(path=endpoint), (200, menu))
        self.browser.options.assert_awaited_once()
        self.assertEqual(self.browser.calls, [])

    async def test_private_session_is_bounded_and_never_echoes_credentials(self):
        endpoint = "/perplexity/session"
        request = {"action": "email", "value": "owner@example.test"}
        self.assertEqual((await self.call(request, secret="wrong", path=endpoint))[0], 401)
        self.assertEqual((await self.call(request, secret="wrong", path="/perplexity/history"))[0], 401)
        self.assertEqual(await self.call({"action": "check"}, path=endpoint),
                         (200, {"state": "needs_sign_in"}))
        self.assertEqual(await self.call(request, path=endpoint), (200, {"state": "code"}))
        self.assertEqual(await self.call(request, path=endpoint), (200, {"state": "cooldown"}))
        self.assertEqual(await self.call({"action": "code", "value": "https://example.test"}, path=endpoint),
                         (200, {"state": "invalid"}))
        self.assertEqual(await self.call({"action": "code", "value": "123456"}, path=endpoint),
                         (200, {"state": "connected"}))

    async def test_authenticated_isolated_capture(self):
        body = {"slug": "thread", "text": "synthetic prompt"}
        self.assertEqual((await self.call(body, secret="wrong"))[0], 401)
        self.assertEqual((await self.call({"slug": None, "text": None}))[0], 400)
        self.assertEqual((await self.call({"slug": "../x", "text": "hi"}))[0], 400)
        self.assertEqual((await self.call(body))[0], 202)
        self.assertEqual((await self.call(body))[0], 409)
        self.assertEqual((await self.call(secret="wrong"))[0], 401)
        self.assertEqual((await self.call(path="/perplexity/" + "b" * 64))[0], 404)
        self.assertEqual((await self.call())[1]["state"], "streaming")
        self.assertEqual((await self.call(path="/status"))[1], {"state": "idle"})
        self.browser.release.set()
        await self.jobs.task
        self.assertEqual((await self.call())[1]["state"], "done")
        self.assertEqual(self.browser.calls, [("thread", "synthetic prompt")])
        self.jobs._expire("a" * 64)
        self.assertEqual((await self.call())[0], 404)
