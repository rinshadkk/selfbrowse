"""A masked value read on one site is typed on another only when the person says so."""
import asyncio

import pytest

pytest.importorskip("mcp")

from mcp.client import Client                      # noqa: E402
from mcp.types import ElicitResult                 # noqa: E402

from selfbrowse import Browser                      # noqa: E402
from selfbrowse import guardrails as gr             # noqa: E402
from selfbrowse.mcp_server import ServerConfig, create_server, parse_args   # noqa: E402

SOURCE = "<p>Passport number N9003156</p><p>Email arjun@example.com</p>"
FORM = '<label>Passport <input id="a"></label><label>Email <input id="b"></label>'


def text_of(res) -> str:
    return "".join(getattr(c, "text", "") for c in res.content)


def ref_of(text: str, needle: str) -> int:
    return next(int(l.split()[0][1:]) for l in text.splitlines() if l.startswith("#") and needle in l)


@pytest.fixture
def pages():
    """Two sites that exist only inside the test browser. Playwright stays on the server's own thread."""
    made = []

    def make(**kw):
        browser = Browser()
        server = create_server(ServerConfig(redact_pii=True, allow_local=True, **kw), browser=browser)
        made.append(server)

        def route():
            context = server.selfbrowse_session.browser.page.context
            context.route("https://source.test/**", lambda r: r.fulfill(content_type="text/html", body=SOURCE))
            context.route("https://form.test/**", lambda r: r.fulfill(content_type="text/html", body=FORM))
        server.selfbrowse_session._pool.submit(route).result()
        return server

    yield make, None
    for s in made:
        s.selfbrowse_session.close()


def fill(server, *, answers=(), type_twice=False):
    """Read the source page, then type its passport placeholder into the form. Returns what the model saw."""
    asked, seen = [], []
    replies = list(answers)

    async def elicit(ctx, params):
        asked.append(params.message)
        return replies.pop(0)

    async def go():
        # "legacy" is the protocol in which a server can put a question to the client (stdio clients today)
        async with Client(server, elicitation_callback=elicit if answers else None, mode="legacy") as c:
            for tool, args in (("browser_goto", {"url": "https://source.test/pdf"}), ("browser_read", {})):
                seen.append(text_of(await c.call_tool(tool, args)))
            snap = text_of(await c.call_tool("browser_goto", {"url": "https://form.test/apply"}))
            ref = ref_of(snap, "Passport")
            seen.append(text_of(await c.call_tool("browser_type", {"ref": ref, "text": "<PASSPORT_1>"})))
            if type_twice:
                seen.append(text_of(await c.call_tool("browser_type", {"ref": ref, "text": "<PASSPORT_1>"})))
            seen.append(text_of(await c.call_tool("browser_snapshot", {})))
    asyncio.run(go())
    return asked, "\n".join(seen)


def value(browser) -> str:
    return browser.page.evaluate("() => document.querySelector('#a').value")


def yes(**content):
    return ElicitResult(action="accept", content={"everything_from_this_source": False, **content})


def test_blocked_by_default(pages):
    make, _ = pages
    server = make()
    asked, seen = fill(server, answers=[yes()])
    session = server.selfbrowse_session
    assert asked == [] and "different site" in seen and "--cross-site ask" in seen and "N9003156" not in seen
    assert session._pool.submit(lambda: value(session.browser)).result() == ""


def test_approved_in_the_client_fills_the_real_value_and_the_model_never_sees_it(pages):
    make, _ = pages
    server = make(cross_site="ask")
    asked, seen = fill(server, answers=[yes()])
    session = server.selfbrowse_session
    typed = session._pool.submit(lambda: value(session.browser)).result()
    assert typed == "N9003156" and len(asked) == 1
    assert "N9003156" not in seen and "N9003156" not in asked[0] and "form.test/apply" in asked[0]


def test_one_approval_covers_a_retype_but_not_another_page(pages):
    make, _ = pages
    server = make(cross_site="ask")
    asked, _ = fill(server, answers=[yes()], type_twice=True)
    assert len(asked) == 1
    session = server.selfbrowse_session

    def elsewhere():
        session.browser.goto("https://form.test/other")
        return session.needs_approval("<PASSPORT_1>")[1], session.guards.restore("<PASSPORT_1>", session.browser.url)[1]
    need, refused = session._pool.submit(elsewhere).result()
    assert need and refused == ["PASSPORT_1"]      # reading the filled form back did not make form.test an origin


@pytest.mark.parametrize("reply", [ElicitResult(action="decline"), ElicitResult(action="cancel")])
def test_refused_means_nothing_is_typed(pages, reply):
    make, _ = pages
    server = make(cross_site="ask")
    asked, seen = fill(server, answers=[reply])
    session = server.selfbrowse_session
    assert len(asked) == 1 and "did not approve" in seen
    assert session._pool.submit(lambda: value(session.browser)).result() == ""


def test_no_way_to_ask_means_nothing_is_typed(pages):
    make, _ = pages
    server = make(cross_site="ask", headed=False)
    _, seen = fill(server)
    assert "no way to ask" in seen and "N9003156" not in seen


@pytest.mark.parametrize("button,expected", [("once", "N9003156"), ("all", "N9003156"), ("no", "")])
def test_approval_in_the_browser_window(pages, button, expected, monkeypatch):
    make, _ = pages
    server = make(cross_site="ask-browser", headed=True)       # the test browser itself stays headless
    shown = {}

    from playwright.sync_api import Page
    real_wait = Page.wait_for_function

    def person(page, expression, **kw):
        if expression == "window.__choice":
            shown["text"] = page.inner_text("body")
            page.click(f"#{button}")
        return real_wait(page, expression, **kw)
    monkeypatch.setattr(Page, "wait_for_function", person)
    _, seen = fill(server)
    session = server.selfbrowse_session
    typed, tabs = session._pool.submit(lambda: (value(session.browser), len(session.browser.page.context.pages))).result()
    assert typed == expected and tabs == 1
    assert "N9003156" in shown["text"] and "source.test" in shown["text"] and "N9003156" not in seen


def test_a_placeholder_from_nowhere_is_not_typed_literally(pages):
    make, _ = pages
    server = make()

    async def go():
        async with Client(server) as c:
            snap = text_of(await c.call_tool("browser_goto", {"url": "https://form.test/apply"}))
            return text_of(await c.call_tool("browser_type", {"ref": ref_of(snap, "Passport"), "text": "<PASSPORT_7>"}))
    out = asyncio.run(go())
    session = server.selfbrowse_session
    assert "not a value this session holds" in out
    assert session._pool.submit(lambda: value(session.browser)).result() == ""


def test_vault_approval_does_not_widen_where_a_value_may_go():
    g = gr.Guards([gr.RedactPII()])
    g.page("Email arjun@example.com", "https://source.test/a")
    assert g.restore("<EMAIL_1>", "https://form.test/x", {"EMAIL_1"})[0] == "arjun@example.com"
    g.page("value arjun@example.com", "https://form.test/x")
    assert g.restore("<EMAIL_1>", "https://form.test/y")[1] == ["EMAIL_1"]


def test_flag():
    assert parse_args([]).cross_site == "block" and parse_args(["--cross-site", "ask"]).cross_site == "ask"


# ── the command line and Python API ──────────────────────────────────────────────

def agent_fill(monkeypatch, answer, window=False, **kw):
    """The same two pages, driven by BrowseAgent. ``answer`` is what the person types in the terminal."""
    from selfbrowse import BrowseAgent, approve
    from tests.conftest import ScriptedLLM

    asked, typed = [], {}

    class Terminal:
        def isatty(self):
            return answer is not None

        def readline(self):
            return answer + "\n"

    monkeypatch.setattr(approve.sys, "stdin", Terminal())
    monkeypatch.setattr("select.select", lambda r, w, x, t=None: (asked.append(1) or r, [], []) if r and isinstance(r[0], Terminal) else ([], [], []))
    browser = Browser()
    browser.start()
    if window:
        browser.headless = False                     # stands in for --headed; the test browser stays hidden
    context = browser.page.context
    context.route("https://source.test/**", lambda r: r.fulfill(content_type="text/html", body=SOURCE))
    context.route("https://form.test/**", lambda r: r.fulfill(content_type="text/html", body=FORM))

    class LLM(ScriptedLLM):
        def complete(self, **call):
            if self.script and self.script[0][0] == "done":
                typed["a"] = value(browser)
            if self.script and self.script[0][0] == "type":
                snap = browser.snapshot().text
                self.script[0] = ("type", {**self.script[0][1], "ref": ref_of(snap, "Passport")})
            return super().complete(**call)

    llm = LLM([("goto", {"url": "https://source.test/pdf"}), ("read", {}), ("goto", {"url": "https://form.test/apply"}),
               ("type", {"ref": 0, "text": "<PASSPORT_1>"}), ("done", {"success": True, "answer": "ok"})])
    try:
        BrowseAgent("copy it", llm=llm, browser=browser, learn=False, allow_local=True,
                    guardrails=[gr.RedactPII()], **kw).run()
    finally:
        browser.close()
    return typed["a"], len(asked), str(llm.seen)


@pytest.mark.parametrize("mode, answer, filled, questions", [
    ("block", "y", "", 0), ("ask", "y", "N9003156", 1), ("ask", "a", "N9003156", 1),
    ("ask", "", "", 1), ("ask", "n", "", 1), ("ask", None, "", 0),
])
def test_agent_asks_in_the_terminal(monkeypatch, mode, answer, filled, questions):
    got, asked, model_saw = agent_fill(monkeypatch, answer, cross_site=mode)
    assert (got, asked) == (filled, questions)
    assert "N9003156" not in model_saw


def test_agent_asks_your_own_handler_without_the_value(monkeypatch):
    requests = []
    got, _, _ = agent_fill(monkeypatch, None, cross_site="ask", handoff=lambda r: requests.append(r) or True)
    assert got == "N9003156" and len(requests) == 1
    assert "<PASSPORT_1>" in requests[0].reason and "N9003156" not in requests[0].reason


@pytest.mark.parametrize("button, filled", [("once", "N9003156"), ("no", "")])
def test_agent_asks_in_the_browser_window(monkeypatch, button, filled):
    from playwright.sync_api import Page
    real = Page.wait_for_function

    def click_then_wait(page, expression, **kw):
        if "__choice" in expression:
            page.click(f"#{button}")
        return real(page, expression, **kw)

    monkeypatch.setattr(Page, "wait_for_function", click_then_wait)
    got, _, _ = agent_fill(monkeypatch, None, window=True, cross_site="ask")
    assert got == filled


def test_cli_cross_site_needs_masking(capsys):
    from selfbrowse.cli import main
    with pytest.raises(SystemExit):
        main(["--cross-site", "ask", "do it"])
    assert "needs --redact-pii" in capsys.readouterr().err


def test_approval_still_asks_with_trace_on_and_the_trace_never_holds_the_value(pages, tmp_path):
    # --trace wraps every tool; the wrapper must still hand browser_type the client connection it asks through
    make, _ = pages
    server = make(cross_site="ask", trace=True, home=str(tmp_path))
    asked, seen = fill(server, answers=[yes()])
    session = server.selfbrowse_session
    assert len(asked) == 1 and session._pool.submit(lambda: value(session.browser)).result() == "N9003156"
    trace = "".join(p.read_text() for p in (tmp_path / "traces").glob("*.jsonl"))
    assert '"browser_type"' in trace and "<PASSPORT_1>" in trace and "N9003156" not in trace
