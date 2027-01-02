"""Exercise the owner-only login handoff without a display or provider account."""
import asyncio
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server-browser"))
from interactive_signin import SigninWindow
from main import status_server


class WindowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.browser = Mock(close=AsyncMock(), start=AsyncMock())
        self.library = Mock(browser=self.browser, lock=asyncio.Lock(), stop=AsyncMock())
        self.session = Mock(close=AsyncMock(), running=False)
        self.prompts = Mock()
        self.prompts.busy.return_value = False
        self.window = SigninWindow(self.library, self.session, self.prompts)
        self.writer = Mock(drain=AsyncMock())

    async def test_disconnect_restarts_capture_and_rejects_concurrent_windows(self):
        started = asyncio.Event()
        async def hold(*_):
            self.browser.close.assert_awaited_once()
            self.browser.start.assert_not_awaited()
            started.set()
            await asyncio.Event().wait()
        with patch("interactive_signin.relay", hold):
            first = asyncio.create_task(self.window.serve(None, self.writer))
            await asyncio.wait_for(started.wait(), 2)
            await self.window.serve(None, self.writer)
            self.assertIn(b"409", self.writer.write.call_args.args[0])
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
        self.browser.start.assert_awaited_once()
        self.assertFalse(self.window.busy())

    async def test_never_interrupt_a_prompt_or_login_check(self):
        self.prompts.busy.return_value = True
        await self.window.serve(None, self.writer)
        self.prompts.busy.return_value = False
        self.session.running = True
        await self.window.serve(None, self.writer)
        self.browser.close.assert_not_awaited()

    async def test_window_rejects_missing_secret_and_defaults_off(self):
        for enabled, expected in (("0", 404), ("1", 401)):
            with patch.dict(os.environ, CHAT_HUB_INTERACTIVE_SIGNIN=enabled):
                server = await status_server(Mock(), "127.0.0.1", 0,
                                             secret="test-secret", chatgpt=self.library)
            async with server:
                reader, writer = await asyncio.open_connection("127.0.0.1", server.sockets[0].getsockname()[1])
                writer.write(b"POST /chatgpt/window HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                self.assertEqual(int((await reader.read()).split()[1]), expected)
                writer.close()
                await writer.wait_closed()
        self.browser.close.assert_not_awaited()
