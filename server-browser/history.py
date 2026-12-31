"""Read the signed-in library in the same proxied context as live prompts."""
import asyncio
from datetime import datetime

from perplexity import HOME, target


async def library_request(page, path, body=None):
    if not page.url.startswith(HOME):
        raise ValueError("Unexpected provider origin")
    status, data = await page.evaluate("""async ([path, body]) => {
        if (location.origin !== "https://www.perplexity.ai") return [0, null];
        const response = await fetch("/rest/thread/" + path, {
            method: body ? "POST" : "GET",
            redirect: "error", mode: "same-origin", cache: "no-store",
            headers: {"Content-Type": "application/json"},
            body: body ? JSON.stringify(body) : undefined,
            signal: AbortSignal.timeout(20000)
        });
        return [response.status, response.ok ? await response.json() : null];
    }""", [path, body])
    if status != 200:
        raise ValueError(f"Library HTTP {status}")
    return data


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError):
        return None


def answer(entry):
    # The final ask_text block already includes all section markdown.
    # Never concatenate it with the sections or store planning blocks.
    sections = []
    for block in entry.get("blocks") or []:
        usage = block.get("intended_usage") or ""
        text = (block.get("markdown_block") or {}).get("answer")
        if not isinstance(text, str) or not text.strip():
            continue
        if usage == "ask_text":
            return text.strip()
        if usage.startswith("ask_text_") and usage.endswith("_markdown"):
            sections.append(text.strip())
    return "\n\n".join(sections)


async def transcript(page, slug):
    if not slug:
        raise ValueError("Missing thread")
    target(slug)
    entries = []
    seen = set()
    while True:
        data = await library_request(page, slug + "?version=2.18&source=default&limit=50"
                                     f"&offset={len(entries)}&from_first=true&with_schematized_response=true")
        if not data.get("entries"):
            raise ValueError("Missing entries")
        for entry in data["entries"]:
            key = entry.get("backend_uuid") or entry.get("uuid")
            if not key or key in seen or entry.get("thread_url_slug") != slug:
                raise ValueError("Wrong or repeated entry")
            seen.add(key)
            entries.append(entry)
        if len(entries) > 256:
            raise ValueError("Thread too large")
        if not data.get("has_next_page"):
            break
        await asyncio.sleep(.5)
    entries.sort(key=lambda e: timestamp(e.get("entry_created_datetime")) or 0)
    turns = [(e.get("query_str"), answer(e)) for e in entries]
    if any(not isinstance(t, str) or not t.strip() for pair in turns for t in pair):
        raise ValueError("Incomplete thread")
    if sum(len(t) for pair in turns for t in pair) > 500_000:
        raise ValueError("Thread too large")
    times = [timestamp(e.get("entry_created_datetime")) for e in entries]
    return {"state": "done", "slug": slug, "turns": turns, "times": times,
            "updated": timestamp(entries[-1].get("entry_updated_datetime")) or times[-1],
            "title": entries[0].get("thread_title")}


async def catalog(page, offset, order):
    rows = await listing(page, offset, order == "oldest", order == "pinned")
    items = []
    for row in rows:
        slug = row["slug"]
        if not slug:
            raise ValueError("Missing slug")
        target(slug)
        items.append({"slug": slug, "revision": row.get("last_query_datetime"),
                      "count": row.get("query_count") or 0})
    return {"items": items}


async def listing(page, offset, ascending=False, pinned=False):
    if pinned:
        name = "list_pinned_ask_threads"
        body = dict(include_assets=True, search_term="", send_last_entry=True,
                    thread_type_filter="asi", with_temporary_threads=False)
    else:
        name = "list_ask_threads"
        body = dict(limit=50, ascending=ascending, offset=offset,
                    search_term="", exclude_asi=False, include_assets=True)
    data = await library_request(page, name + "?version=2.18&source=default", body)
    if not isinstance(data, list):
        raise ValueError("Unexpected library response")
    return data
