"""
Ask the person before a masked value is typed on a site it did not come from, and remember what they allowed.

The question is asked in the terminal, or in a new tab that Selfbrowse writes itself. Pages in other tabs cannot
reach that tab, and the model cannot either: the browser's thread waits here, so no tool call runs until the person
has answered.
"""
from __future__ import annotations

import sys
from html import escape
from typing import Any
from urllib.parse import urlparse


def page_key(url: str) -> str:
    u = urlparse(url)
    return f"{u.netloc}{u.path}"


class Approvals:
    """What the person has allowed: a value on a page, or everything from one source on a page."""

    def __init__(self) -> None:
        self._values: set[tuple[str, str]] = set()     # (token, page)
        self._sources: set[tuple[str, str]] = set()    # (source sites, page)

    def _allowed(self, name: str, source: str, page: str) -> bool:
        return (name, page) in self._values or (source, page) in self._sources

    def pending(self, vault: Any, text: str, url: str) -> "tuple[str, list[tuple[str, str, str]]]":
        """The page, and the ``(token, value, sources)`` in ``text`` the person still has to be asked about."""
        page = page_key(url)
        return page, [i for i in vault.elsewhere(text, url) if not self._allowed(i[0], i[2], page)]

    def allow(self, page: str, items: "list[tuple[str, str, str]]", choice: str) -> None:
        self._values.update((name, page) for name, _, _ in items)
        if choice == "all":
            self._sources.update((source, page) for _, _, source in items)

    def approved(self, vault: Any, text: str, url: str) -> set[str]:
        """Tokens in ``text`` approved for the page at ``url`` (it may have moved since the question)."""
        page = page_key(url)
        return {name for name, _, source in vault.elsewhere(text, url) if self._allowed(name, source, page)}


def ask_in_terminal(items: "list[tuple[str, str, str]]", destination: str, timeout: float = 120) -> "str | None":
    """Returns "once", "all" or "no", or None when there is no terminal to ask in. Only "y" or "a" allows."""
    if not sys.stdin or not sys.stdin.isatty():
        return None
    err = sys.stderr
    clean = lambda s: "".join(c if c.isprintable() else "?" for c in s)       # values come from web pages
    sources = ", ".join(sorted({s for _, _, s in items}))
    err.write("\a\n┌─ Send this to another site? ─────────────────────\n"
              f"│ To:    {clean(destination)}\n"
              + "".join(f"│ <{n}> = {clean(v)}   (read on {clean(s)})\n" for n, v, s in items)
              + f"│ y + Enter = allow this, a + Enter = allow everything from {clean(sources)} on this page,\n"
                "│ Enter = don't allow. The model has not seen the real value.\n"
                "└────────────────────────────────────────────────────\n")
    err.flush()
    try:
        import select
        ready, _, _ = select.select([sys.stdin], [], [], timeout)
        if not ready:
            err.write("(no answer, not allowed)\n")
            return "no"
    except (ImportError, OSError, ValueError):       # e.g. select on stdin is unsupported (Windows)
        pass
    return {"y": "once", "yes": "once", "a": "all"}.get(sys.stdin.readline().strip().lower(), "no")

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
