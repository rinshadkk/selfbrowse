"""
Ask the person, in the browser window, before a masked value is typed on a site it did not come from.

The question is shown in a new tab that Selfbrowse writes itself. Pages in other tabs cannot reach it, and the
model cannot either: the browser's worker thread waits here, so no tool call runs until the person has answered.
"""
from __future__ import annotations

from html import escape
from typing import Any

_PAGE = """<!doctype html><meta charset="utf-8"><title>Selfbrowse: approval needed</title>
<style>
 body{{font:16px/1.5 system-ui,sans-serif;max-width:40em;margin:3em auto;padding:0 1em;color:#17202B;background:#fff}}
 table{{border-collapse:collapse;width:100%;margin:1em 0}} td,th{{border:1px solid #ccd;padding:.4em .6em;text-align:left}}
 code{{word-break:break-all}} button{{font:inherit;padding:.5em 1em;margin:0 .5em .5em 0;border:1px solid #17202B;
 border-radius:6px;background:#fff;cursor:pointer}} #once{{background:#F5D547}}
</style>
<h1>Send this to another site?</h1>
<p>The assistant wants to type the following into <code>{destination}</code>. The assistant has not seen the real value.</p>
<table><tr><th>Placeholder</th><th>Real value</th><th>Read on</th></tr>{rows}</table>
<button id="once">Allow this</button>
<button id="all">Allow everything from {sources} on this page</button>
<button id="no">Don't allow</button>
<script>for (const b of document.querySelectorAll("button")) b.onclick = () => {{ window.__choice = b.id }};</script>
"""


def ask_in_browser(browser: Any, items: "list[tuple[str, str, str]]", destination: str, timeout: float = 120) -> str:
    """``items`` are ``(placeholder name, real value, where it was read)``. Returns "once", "all" or "no".
    No answer in ``timeout`` seconds, or a closed tab, is "no"."""
    previous = browser.page
    page = None
    try:
        page = browser.page.context.new_page()
        rows = "".join(f"<tr><td><code>&lt;{escape(n)}&gt;</code></td><td><code>{escape(v)}</code></td><td>{escape(s)}</td></tr>"
                       for n, v, s in items)
        page.set_content(_PAGE.format(destination=escape(destination), rows=rows,
                                      sources=escape(", ".join(sorted({s for _, _, s in items})))))
        page.bring_to_front()
        page.wait_for_function("window.__choice", timeout=timeout * 1000)
        choice = page.evaluate("window.__choice")
        return choice if choice in ("once", "all") else "no"
    except Exception:
        return "no"
    finally:
        try:
            if page is not None:
                page.close()
        finally:
            browser._page = previous                     # opening a tab moved the browser's focus to it
            try:
                previous.bring_to_front()
            except Exception:
                pass
