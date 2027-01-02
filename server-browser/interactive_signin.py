"""Temporary owner sign-in. Chromium and the X display never listen on TCP."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import os
from pathlib import Path
import tempfile

LIFETIME = 600
DISPLAY = ":87"
LOGIN = "https://chatgpt.com/auth/login"


def request_browser_close():
    # Ask Chromium to close its windows normally so even cookies created just
    # before Done reach the profile. This display contains only the login UI.
    from Xlib import X, display, protocol
    screen = display.Display(DISPLAY)
    try:
        delete = screen.intern_atom("WM_DELETE_WINDOW")
        for window in screen.screen().root.query_tree().children:
            if delete in (window.get_wm_protocols() or ()):
                window.send_event(protocol.event.ClientMessage(
                    window=window, client_type=screen.intern_atom("WM_PROTOCOLS"),
                    data=(32, [delete, X.CurrentTime, 0, 0, 0])))
        screen.sync()
    finally:
        screen.close()


@asynccontextmanager
async def program(home, *args):
    # The login process has no capture proxy, debugging port or control secret.
    env = {"HOME": str(home), "DISPLAY": DISPLAY, "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
    proc = await asyncio.create_subprocess_exec(
        *args, env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        yield proc
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 8)
            except asyncio.TimeoutError:
                with suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()


async def wait_socket(path, process):
    for _ in range(100):
        if process.returncode is not None:
            raise OSError("sign-in process exited")
        if path.is_socket():
            return
        await asyncio.sleep(.05)
    raise TimeoutError("sign-in socket unavailable")


@asynccontextmanager
async def display(browser):
    with tempfile.TemporaryDirectory(prefix="chat-signin-") as directory:
        socket = Path(directory) / "rfb.sock"
        async with program(browser.root, "Xvfb", DISPLAY, "-screen", "0", "800x800x24",
                           "-nolisten", "tcp", "-noreset") as x:
            await wait_socket(Path("/tmp/.X11-unix/X87"), x)
            async with program(browser.root, "x11vnc", "-norc", "-display", DISPLAY,
                               "-unixsock", str(socket), "-rfbport", "0", "-no6", "-noipv6",
                               "-noremote", "-nosel", "-noclipboard", "-nosetclipboard",
                               "-nopw", "-once", "-noxdamage") as vnc:
                await wait_socket(socket, vnc)
                async with program(browser.root, os.environ.get("CHAT_HUB_CHROMIUM", "/usr/bin/chromium"),
                                   "--user-data-dir=" + str(browser.profile), "--no-first-run",
                                   "--no-default-browser-check", "--disable-background-networking",
                                   "--disable-dev-shm-usage", "--disable-extensions", "--disable-sync",
                                   "--disable-session-crashed-bubble", "--password-store=basic",
                                   "--window-position=0,0", "--window-size=800,800", LOGIN) as chrome:
                    reader, writer = await asyncio.open_unix_connection(str(socket))
                    try:
                        yield reader, writer, chrome
                    finally:
                        writer.close()
                        with suppress(OSError):
                            await writer.wait_closed()
                        if chrome.returncode is None:
                            # The process context terminates an unresponsive
                            # window after this bounded graceful exit attempt.
                            with suppress(Exception):
                                await asyncio.wait_for(asyncio.to_thread(request_browser_close), 2)
                                await asyncio.wait_for(chrome.wait(), 5)


async def pipe(reader, writer):
    while chunk := await reader.read(32768):
        writer.write(chunk)
        await writer.drain()


async def relay(browser, reader, writer):
    async with display(browser) as (frames, inputs, chrome):
        writer.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
        await writer.drain()
        tasks = [asyncio.create_task(job) for job in
                 (pipe(reader, inputs), pipe(frames, writer), chrome.wait())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED, timeout=LIFETIME)
        finally:
            writer.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class SigninWindow:
    def __init__(self, library, session, prompts):
        self.library = library
        self.session = session
        self.prompts = prompts
        self.active = None

    def busy(self):
        return bool(self.active or self.session.running or self.library.lock.locked()
                    or (self.prompts and self.prompts.busy()))

    async def serve(self, reader, writer):
        if self.busy():
            writer.write(b"HTTP/1.1 409 Conflict\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return
        self.active = asyncio.current_task()
        browser = self.library.browser
        try:
            await self.library.stop()
            await self.session.close()
            self.library.change("needs_sign_in")
            await browser.close()
            try:
                await relay(browser, reader, writer)
            finally:
                # Restore the normal proxied context before accepting commands.
                await browser.start()
                if self.prompts:
                    self.prompts.last = "idle"
        except Exception as exc:
            # Never include browser data, URLs or user input in logs.
            print("ChatGPT sign-in window closed:", type(exc).__name__, flush=True)
        finally:
            self.active = None
