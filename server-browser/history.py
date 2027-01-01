"""Read the signed-in library in the same proxied context as live prompts."""
import asyncio
from datetime import datetime
from urllib.parse import quote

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
        if (!response.ok) return [response.status, null];
        const data = await response.json();
        // Drop credentials, sources and large non-transcript blocks in the tab.
        if (body) return [response.status, data.map(({slug, context_uuid, last_query_datetime, query_count}) =>
            ({slug, context_uuid, last_query_datetime, query_count}))];
        const entries = data.entries.map(e => ({
            backend_uuid: e.backend_uuid, uuid: e.uuid, context_uuid: e.context_uuid,
            thread_url_slug: e.thread_url_slug, thread_title: e.thread_title,
            query_str: e.query_str, status: e.status,
            entry_created_datetime: e.entry_created_datetime, entry_updated_datetime: e.entry_updated_datetime,
            blocks: (e.blocks || []).map(b => ({intended_usage: b.intended_usage,
                markdown_block: {answer: b.markdown_block?.answer}}))
        }));
        return [response.status, {entries, has_next_page: data.has_next_page, next_cursor: data.next_cursor}];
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


async def transcript(page, slug, context=None):
    if not slug:
        raise ValueError("Missing thread")
    target(slug)
    entries = []
    seen = set()
    cursors = set()
    continuation = ""
    while True:
        data = await library_request(page, slug + "?version=2.18&source=default&limit=50"
                                     "&from_first=true&with_schematized_response=true" + continuation)
        if not data.get("entries"):
            raise ValueError("Missing entries")
        for entry in data["entries"]:
            key = entry.get("backend_uuid") or entry.get("uuid")
            # Later pages can use a previous title slug. Bind aliases to
            # the signed-in listing or the first exact match, never a URL.
            identity = entry.get("context_uuid")
            same_slug = entry.get("thread_url_slug") == slug
            if not key or key in seen or (not same_slug and not (context and identity == context)):
                raise ValueError("Wrong or repeated entry")
            if not context and same_slug and isinstance(identity, str):
                context = identity
            seen.add(key)
            entries.append(entry)
        if len(entries) > 256:
            raise ValueError("Thread too large")
        if not data.get("has_next_page"):
            break
        # With from_first=true a numeric offset replays the first page.
        cursor = data.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or len(cursor) > 4096 or cursor in cursors:
            raise ValueError("Invalid history cursor")
        cursors.add(cursor)
        continuation = "&cursor=" + quote(cursor, safe="")
        await asyncio.sleep(.5)
    entries.sort(key=lambda e: timestamp(e.get("entry_created_datetime")) or 0)
    turns = []
    for entry in entries:
        question, reply = entry.get("query_str"), answer(entry)
        if not isinstance(question, str) or not question.strip():
            raise ValueError("Missing question")
        # A failed search or a completed entry with no textual response
        # belongs in history. Do not mark a pending live answer complete.
        if not reply and entry.get("status") not in ("COMPLETED", "FAILED"):
            raise ValueError("Incomplete thread")
        turns.append((question, reply or None))
    if sum(len((t or "").encode()) for pair in turns for t in pair) > 2_000_000:
        raise ValueError("Thread too large")
    times = [timestamp(e.get("entry_created_datetime")) for e in entries]
    return {"state": "done", "slug": slug, "turns": turns, "times": times,
            "reply_complete": entries[-1].get("status") == "COMPLETED",
            "updated": timestamp(entries[-1].get("entry_updated_datetime")) or times[-1],
            "title": entries[0].get("thread_title")}


async def catalog(page, offset, order, contexts=None):
    rows = await listing(page, offset, order == "oldest", order == "pinned")
    items = []
    for row in rows:
        slug = row["slug"]
        if not slug:
            raise ValueError("Missing slug")
        target(slug)
        if contexts is not None and isinstance(row.get("context_uuid"), str):
            contexts[slug] = row["context_uuid"]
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
