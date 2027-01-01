"""Perplexity new-chat controls. Only explicit, matched choices may be submitted."""
import asyncio
import base64
import re
from pathlib import PurePath

MODES = {"research": "Deep Research", "council": "Model Council", "learn": "Learn Step by Step"}
TYPES = {
    "txt": "text/plain", "md": "text/markdown", "csv": "text/csv", "json": "application/json",
    "pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "webp": "image/webp", "heic": "image/heic", "gif": "image/gif",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
MAX_BYTES = 8 * 1024 * 1024
MODEL = re.compile(r"[\w][\w .()+/-]{0,79}")
ADD = "Add files, plugins, and more"


def parse_options(raw, slug, text):
    if raw is None:
        return None
    if slug or not text or not isinstance(raw, dict) or set(raw) - {"mode", "model", "files"}:
        raise ValueError("Invalid new chat options")
    mode, model = raw.get("mode", "search"), raw.get("model", "")
    if not isinstance(mode, str) or (mode != "search" and mode not in MODES):
        raise ValueError("Invalid mode")
    if not isinstance(model, str) or model and (mode != "search" or not MODEL.fullmatch(model)):
        raise ValueError("Invalid model")
    files = raw.get("files", [])
    if not isinstance(files, list) or len(files) > 3:
        raise ValueError("Invalid attachments")
    total, uploads = 0, []
    for item in files:
        if not isinstance(item, dict) or set(item) != {"name", "data"}:
            raise ValueError("Invalid attachment")
        name, data = item["name"], item["data"]
        if (not isinstance(name, str) or not re.fullmatch(r"[^/\\:\x00-\x1f\x7f]{1,160}", name)
                or not isinstance(data, str) or name in [u["name"] for u in uploads]):
            raise ValueError("Invalid attachment name")
        kind = TYPES.get(PurePath(name).suffix[1:].lower())
        content = base64.b64decode(data, validate=True)
        total += len(content)
        if not kind or not content or total > MAX_BYTES:
            raise ValueError("Unsupported attachment")
        uploads.append({"name": name, "mimeType": kind, "buffer": content})
    return {"mode": mode, "model": model, "files": uploads}


def toolbar(editor):
    return editor.locator('xpath=ancestor::*[.//button[@aria-label="Search"]][1]')


async def model_rows(page, area):
    await area.locator('button[aria-haspopup="menu"]:visible').click(timeout=5000)
    rows = page.locator('[role="menuitemradio"]:visible:not([aria-disabled="true"]):not([data-disabled])')
    await rows.first.wait_for(timeout=4000)
    return rows, [(await row.inner_text()).strip().split("\n")[0].strip() for row in await rows.all()]


async def available(page, editor):
    area = toolbar(editor)
    rows, names = await model_rows(page, area)
    models = [n for n in names if MODEL.fullmatch(n)]
    selected = next((name for name, checked in zip(names, await rows.evaluate_all(
        "els => els.map(el => el.getAttribute('aria-checked') === 'true')")) if checked and name in models), "")
    await page.keyboard.press("Escape")
    await area.get_by_role("button", name=ADD, exact=True).click(timeout=4000)
    choices = page.locator('[role="option"]:visible:not([aria-disabled="true"])')
    await choices.first.wait_for(timeout=4000)
    labels = [label.split("\n")[0].strip() for label in await choices.all_inner_texts()]
    return {"state": "ready", "models": models, "selected": selected,
            "modes": [key for key, name in MODES.items() if name in labels],
            "files": "Add images and files" in labels and bool(await page.locator('input[type=file]').count())}


async def configure(page, editor, options):
    area = toolbar(editor)
    search = area.get_by_role("button", name="Search", exact=True)
    if await search.get_attribute("aria-pressed", timeout=5000) != "true":
        await search.click(timeout=4000)
    for name in MODES.values():
        remove = area.get_by_role("button", name="Remove " + name, exact=True)
        if await remove.count():
            await remove.click(timeout=4000)
    if options["mode"] != "search":
        name = MODES[options["mode"]]
        await area.get_by_role("button", name=ADD, exact=True).click(timeout=4000)
        await page.get_by_role("option", name=name, exact=True).click(timeout=4000)
        await area.get_by_role("button", name="Remove " + name, exact=True).wait_for(timeout=5000)
    elif options["model"]:
        rows, names = await model_rows(page, area)
        choice = options["model"]
        if names.count(choice) != 1:
            raise ValueError("Model unavailable")
        row = rows.nth(names.index(choice))
        if await row.get_attribute("aria-checked") != "true":
            await row.click(timeout=5000)
            await page.keyboard.press("Escape")
            rows, names = await model_rows(page, area)
            if await rows.nth(names.index(choice)).get_attribute("aria-checked") != "true":
                raise ValueError("Model not selected")
        await page.keyboard.press("Escape")


UPLOAD = "https://ppl-ai-file-upload.s3.amazonaws.com/"


def upload_request(request):
    return (request.url.startswith(UPLOAD) and request.method == "POST"
            and request.resource_type in ("xhr", "fetch") and not request.is_navigation_request())


async def attach(page, editor, files):
    area = toolbar(editor)
    field = area.locator("input[type=file]")
    if not await field.count():
        field = page.locator("input[type=file]")
    # Keep the exception to the provider allowlist on this page and only
    # during an explicit upload. A failed chip can still display a filename.
    accepted = set()

    async def transfer(route, request):
        if upload_request(request) and request.frame == page.main_frame:
            await route.continue_()
        else:
            await route.abort("blockedbyclient")

    def received(response):
        if response.ok and upload_request(response.request):
            accepted.add(response.request)

    pattern = UPLOAD + "**"
    await page.route(pattern, transfer)
    page.on("response", received)
    try:
        await field.set_input_files(files, timeout=8000)
        submit = area.get_by_role("button", name="Submit", exact=True)
        for _ in range(120):
            if len(accepted) == len(files) and await submit.is_enabled(timeout=4000):
                ready = await page.evaluate("""names => {
                    const labels = [...document.querySelectorAll('[title],[aria-label],[alt]')]
                        .map(n => [n.title,n.getAttribute('aria-label'),n.getAttribute('alt')].join(' '));
                    const text = document.body.innerText;
                    return names.every(name => text.includes(name) || labels.some(t => t.includes(name)));
                }""", [item["name"] for item in files])
                if ready and not await area.locator('[aria-busy=true],[role=progressbar],[role=alert]').count():
                    return
            await asyncio.sleep(.4)
        raise ValueError("Upload not confirmed")
    finally:
        page.remove_listener("response", received)
        await page.unroute(pattern, transfer)
