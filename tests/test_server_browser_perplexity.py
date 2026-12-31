"""Synthetic-only tests for the owner browser. No provider traffic."""
import asyncio
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server-browser"))
from main import status_server
from perplexity import HOME, PerplexityJobs, allowed, target, thread


class Policy(unittest.TestCase):
    def test_strict_thread_destination(self):
        for bad in ["..", ".hidden", "a..b", "foo/", "x?y", "x%2fy", "x#f", "https://example.test", 3]:
            with self.assertRaises(ValueError):
                target(bad)
        self.assertEqual(target(None), HOME)
        self.assertEqual(thread(target("synthetic-q_3.4") + "?ignored"), "synthetic-q_3.4")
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

    async def test_private_session_is_bounded_and_never_echoes_credentials(self):
        endpoint = "/perplexity/session"
        request = {"action": "email", "value": "owner@example.test"}
        self.assertEqual((await self.call(request, secret="wrong", path=endpoint))[0], 401)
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
