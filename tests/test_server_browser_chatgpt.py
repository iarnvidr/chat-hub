import asyncio
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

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

    async def test_email_failure_states_and_redirect(self):
        auth = ChatGPTSession(Mock(), self.collector)
        body = {"action": "email", "value": "owner@example.test"}
        auth.step = AsyncMock(side_effect=TimeoutError())
        self.assertEqual(await auth.connect(body), "email_failed")

        async def redirect(*args):
            auth.navigation(Mock(url="https://accounts.google.com/"))
            raise RuntimeError()

        auth.step = redirect
        self.assertEqual(await auth.connect(body), "federated")

    async def test_verification_can_finish_on_the_original_page(self):
        from chatgpt_session import VERIFICATION, VERIFY
        import time
        auth = ChatGPTSession(Mock(), self.collector)
        auth.last = time.monotonic()
        auth.pending = True
        page = auth.page = Mock(url="https://auth.openai.com/oauth/authorize")
        page.is_closed.return_value = False
        page.close = AsyncMock()
        page.get_by_text.return_value.first.is_visible = AsyncMock(return_value=False)
        page.locator.side_effect = lambda selector: Mock(count=AsyncMock(return_value=int(
            selector == (VERIFICATION if page.url.endswith('/authorize') else VERIFY))))
        with patch('chatgpt_session.asyncio.sleep', new=AsyncMock()):
            self.assertEqual(await auth.connect({"action":"check"}), "challenge")
            page.close.assert_not_awaited()
            page.url = "https://auth.openai.com/email-verification"
            self.assertEqual(await auth.connect({"action":"check"}), "code")
        auth.browser.context.new_page.assert_not_called()
        await auth.close()

    async def test_email_option_can_load_after_password_field(self):
        from chatgpt_session import APP, LOGIN_BUTTON, VERIFY
        page = Mock(url="https://chatgpt.com/")
        page.goto = AsyncMock()
        page.close = AsyncMock()
        page.is_closed.return_value = False
        controls = Mock()
        controls.first = controls.last = controls
        controls.fill = controls.wait_for = AsyncMock()
        controls.count = AsyncMock(return_value=0)
        controls.is_visible = AsyncMock(return_value=False)
        controls.click = AsyncMock()
        page.locator.side_effect = lambda selector: Mock(count=AsyncMock(return_value=int(
            selector == LOGIN_BUTTON or 'type="password"' in selector or
            (selector == VERIFY and page.url.endswith('/email-verification')))),
            first=controls)
        submit = Mock()
        submit.last.click = AsyncMock(side_effect=lambda **kw: setattr(
            page, "url", "https://auth.openai.com/log-in/password"))
        page.get_by_role.side_effect = lambda role, name, **kw: submit if name == 'Continue' else controls
        option = Mock()
        option.first.is_visible = AsyncMock(side_effect=[False, True])
        option.first.click = AsyncMock(side_effect=lambda **kw: setattr(
            page, "url", "https://auth.openai.com/email-verification"))
        page.get_by_text.side_effect = lambda pattern: controls if pattern is APP else option
        browser = Mock()
        browser.context.new_page = AsyncMock(return_value=page)
        auth = ChatGPTSession(browser, self.collector)
        with patch('chatgpt_session.asyncio.sleep', new=AsyncMock()):
            result = await auth.connect({"action":"email", "value":"owner@example.test"})
            self.assertEqual(result, "code")
            self.assertEqual(await auth.connect({"action":"check"}), "code")
        option.first.click.assert_awaited_once()
        await auth.close()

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
