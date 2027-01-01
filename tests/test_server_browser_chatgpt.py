import asyncio
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server-browser"))
from chatgpt_library import ChatGPTLibrary, Inventory, revision
from chatgpt_session import ChatGPTSession, email_verification
from main import status_server

ID = "123e4567-e89b-12d3-a456-426614174000"


class Listing(unittest.TestCase):
    def test_only_first_party_email_verification(self):
        self.assertTrue(email_verification("https://auth.openai.com/email-verification"))
        for url in ("https://accounts.google.com/email-verification",
                    "https://auth.openai.com.attacker.test/email-verification",
                    "https://auth.openai.com/mfa", "https://chatgpt.com/c/123"):
            self.assertFalse(email_verification(url))

    def test_records_only_identity_and_latest_revision(self):
        inv = Inventory()
        inv.listing("active", {"total": 2, "items": [
            {"id": ID, "title": "not retained", "update_time": 11},
            {"id": ID, "update_time": 9}, {"id": "https://example.test/"}]})
        self.assertEqual(inv.items, {ID: 11})
        self.assertFalse(inv.covered("active"))
        inv.listing("active", {"total": 2, "items": [{"id": ID[:-1] + "1"}]})
        self.assertTrue(inv.covered("active"))
        self.assertFalse(inv.covered("archived"))
        inv.listing("archived", {"total": 0, "items": []})
        self.assertTrue(inv.covered("archived"))
        self.assertEqual(revision("2026-01-01T00:00:00Z"), 1767225600)
        self.assertIsNone(revision("NaN"))
        self.assertIsNone(revision(None))


class History(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.collector = Mock()
        self.library = ChatGPTLibrary(Mock(), self.collector)
        self.library.scan = AsyncMock()

    async def test_only_discovered_ids_may_be_visited(self):
        self.library.change("ready")
        with self.assertRaises(ValueError):
            await self.library.command({"visit": ID})
        for payload in ({}, {"offset": -1}, {"offset": True}, {"scan": True, "visit": ID}):
            with self.assertRaises(ValueError):
                await self.library.command(payload)
        self.library.rows = [{"id": ID, "updated": 14}] * 201
        page = await self.library.command({"offset": 0})
        self.assertTrue(page["more"])
        page = await self.library.command({"offset": 200})
        self.assertFalse(page["more"])
        self.assertEqual(len(page["items"]), 1)

    async def test_rejects_unsolicited_codes_and_passwords(self):
        auth = ChatGPTSession(Mock(), self.collector)
        auth.step = AsyncMock()
        for body in ({"action": "password", "value": "test"}, {"action": "code", "value": "123456"},
                     {"action": "check", "value": "test"}, {"action": "email", "value": "bad"}):
            self.assertEqual(await auth.connect(body), "invalid")
        auth.step.assert_not_awaited()

    async def test_history_control_requires_secret(self):
        server = await status_server(self.collector, "127.0.0.1", 0, secret="synthetic-secret", chatgpt=self.library)
        try:
            for auth, expected in (("bad", 401), ("synthetic-secret", 200)):
                r, w = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
                body = '{"scan":true}'
                w.write((f"POST /chatgpt/history HTTP/1.1\r\nAuthorization: Bearer {auth}\r\n"
                         f"Content-Length: {len(body)}\r\n\r\n{body}").encode())
                await w.drain()
                self.assertEqual(int((await r.read()).split()[1]), expected)
                w.close()
                await w.wait_closed()
            self.library.scan.assert_awaited_once()
        finally:
            server.close()
            await server.wait_closed()
            await self.library.stop()
