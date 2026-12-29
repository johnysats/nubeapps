"""Browser behaviour tests for the preview page (U3 accessibility, U4 keyboard boxes, U5 mobile layout).

Separate from test_anonpdf.py because it needs Playwright + Chromium (requirements-dev.txt).
Starts its own server on a free 127.0.0.1 port. Exits non-zero on any failure.
"""

import hashlib
import json
import os
import re
import select
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass

import pymupdf

from tests.statements.fixtures import layout_a

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sys.exit("Playwright is not installed: pip install -r requirements-dev.txt && python -m playwright install chromium")

ROOT = os.path.dirname(os.path.abspath(__file__))
failures: list[str] = []


def check(name: str, condition: bool) -> None:
    print(("PASS" if condition else "FAIL"), name)
    if not condition:
        failures.append(name)


def make_pdf() -> bytes:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Mail: ana@example.com", fontsize=11)
    return doc.tobytes()


PORT_TIMEOUT_SECONDS = 30
SERVER_CODE = """
import socket, sys, uvicorn
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1], flush=True)
uvicorn.Server(uvicorn.Config("main:app", log_level="warning")).run(sockets=[s])
"""


def start_server() -> tuple[subprocess.Popen, str]:
    """The server binds port 0 itself and reports the port it got, so no port is ever released and re-bound."""
    # The child writes only the port line to stdout (uvicorn logs go to stderr), so the pipe cannot fill up.
    proc = subprocess.Popen([sys.executable, "-c", SERVER_CODE], cwd=ROOT, stdout=subprocess.PIPE, text=True)
    ready, _, _ = select.select([proc.stdout], [], [], PORT_TIMEOUT_SECONDS)
    port = proc.stdout.readline().strip() if ready else ""
    if not port.isdigit():
        proc.kill()
        sys.exit("test server did not report a port")
    base = f"http://127.0.0.1:{port}"
    for _ in range(240):
        try:
            urllib.request.urlopen(base + "/", timeout=1)
            return proc, base
        except Exception:
            if proc.poll() is not None:
                break
            time.sleep(0.25)
    proc.kill()
    sys.exit("test server did not start")


@dataclass(frozen=True)
class BoxConstants:
    x: float
    y: float
    w: float
    h: float
    big: float
    small: float


def template_constants() -> BoxConstants:
    """Keyboard-box geometry read from templates/preview.html so the expectations cannot drift."""
    with open(os.path.join(ROOT, "templates", "preview.html"), encoding="utf-8") as f:
        src = f.read()
    num = r"(-?\d*\.?\d+)"
    box_match = re.search(rf"box: \{{ x: {num}, y: {num}, width: {num}, height: {num} \}}", src)
    step_match = re.search(rf"const step = e\.altKey \? {num} : {num};", src)
    if not box_match or not step_match:
        sys.exit("template constants not found in templates/preview.html (initial box / step)")
    x, y, w, h = map(float, box_match.groups())
    return BoxConstants(x, y, w, h, big=float(step_match.group(1)), small=float(step_match.group(2)))


def corpus_pdf(name: str) -> bytes:
    with open(os.path.join(ROOT, "tests", "corpus", name), "rb") as f:
        return f.read()


def open_preview(ctx, base: str, pdf: bytes | None = None):
    """Upload the PDF and return the preview page (errors are collected in page.errors)."""
    r = ctx.request.post(base + "/upload", multipart={"file": {"name": "u.pdf", "mimeType": "application/pdf", "buffer": pdf or make_pdf()}}, max_redirects=0)
    page = ctx.new_page()
    page.errors = []
    page.on("console", lambda m: m.type == "error" and page.errors.append(m.text))
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.goto(base + r.headers["location"])
    page.wait_for_selector(".overlay")
    expect(page.locator(".page-wrap img").first).to_have_js_property("complete", True)
    return page


def announced(page, text: str) -> bool:
    try:
        expect(page.locator("#announcer")).to_contain_text(text, timeout=2000)
        return True
    except Exception:
        return False


def tab_to(page, selector: str, limit: int = 80) -> bool:
    """Press Tab until the focused element matches selector."""
    page.evaluate("document.activeElement.blur()")
    for _ in range(limit):
        page.keyboard.press("Tab")
        if page.evaluate("s => document.activeElement.matches(s)", selector):
            return True
    return False


def box_geometry(page) -> dict:
    """The drawn keyboard box as page fractions, measured from real bounding boxes."""
    return page.evaluate("""() => {
        const b = document.querySelector('.draw-box').getBoundingClientRect();
        const i = document.querySelector('.page-wrap img').getBoundingClientRect();
        return { x: (b.left - i.left) / i.width, y: (b.top - i.top) / i.height, w: b.width / i.width, h: b.height / i.height };
    }""")


def near(a: dict, b: tuple, tol: float = 0.006) -> bool:
    return all(abs(a[k] - v) < tol for k, v in zip(("x", "y", "w", "h"), b))


def finding_checks(ctx, base: str) -> None:
    page = open_preview(ctx, base)
    check("u3: finding box is reachable with Tab", tab_to(page, ".overlay[role=checkbox]"))
    box = page.locator(".overlay[role=checkbox]:focus")
    check("u3: finding box has an accessible name with type, value and page", "Email: ana@example.com" in (box.get_attribute("aria-label") or "") and "página 1" in (box.get_attribute("aria-label") or ""))
    check("u3: finding box starts checked", box.get_attribute("aria-checked") == "true")
    row = page.locator("li[data-id] input[type=checkbox]")
    check("u3: list row starts checked", row.is_checked())
    page.keyboard.press("Space")
    check("u3: Space unchecks the box", page.locator(".overlay[role=checkbox]").first.get_attribute("aria-checked") == "false")
    check("u3: matching list row follows", not row.is_checked())
    check("u3: change is announced", announced(page, "se conservará"))
    check("u3: focus stays on the box after re-render", page.evaluate("document.activeElement.classList.contains('overlay')"))
    page.keyboard.press("Enter")
    check("u3: Enter checks it again with its row", page.locator(".overlay[role=checkbox]").first.get_attribute("aria-checked") == "true" and row.is_checked() and announced(page, "se eliminará"))
    btn = page.locator("#manualMode")
    check("draw: the button comes before the findings list", page.evaluate(
        "!!(document.getElementById('manualMode').compareDocumentPosition(document.getElementById('findingsList')) & Node.DOCUMENT_POSITION_FOLLOWING)"))
    check("u3: draw-mode button starts unpressed", btn.get_attribute("aria-pressed") == "false")
    btn.click()
    check("u3: draw-mode button becomes pressed", btn.get_attribute("aria-pressed") == "true")
    btn.click()
    check("u3: draw-mode button unpresses", btn.get_attribute("aria-pressed") == "false")
    check("u3: no console or page errors", page.errors == [])
    page.close()


def keyboard_box_checks(ctx, base: str, k: BoxConstants) -> None:
    page = open_preview(ctx, base)
    initial = (k.x, k.y, k.w, k.h)
    after_small_move = (k.x + k.small, k.y, k.w, k.h)
    after_big_move = (k.x + k.small, k.y + k.big, k.w, k.h)
    resized = (k.x + k.small, k.y + k.big, k.w + k.small, k.h + k.small)
    wrap = page.locator(".page-wrap")
    check("u4: page is not a tab stop outside draw mode", wrap.evaluate("w => w.tabIndex") == -1 and not tab_to(page, ".page-wrap"))
    page.locator("#manualMode").click()
    check("u4: page is a tab stop in draw mode", wrap.evaluate("w => w.tabIndex") == 0 and tab_to(page, ".page-wrap"))
    page.keyboard.press("Enter")
    page.wait_for_selector(".draw-box")
    check("u4: Enter creates a centred box and focuses it", near(box_geometry(page), initial) and page.evaluate("document.activeElement.classList.contains('draw-box')"))
    check("u4: box creation is announced", announced(page, "Recuadro creado"))
    page.keyboard.press("ArrowRight")
    check("u4: ArrowRight moves the box by one small step", near(box_geometry(page), after_small_move))
    page.keyboard.press("Alt+ArrowDown")
    check("u4: Alt+ArrowDown moves it by one big step", near(box_geometry(page), after_big_move))
    page.keyboard.press("Shift+ArrowRight")
    page.keyboard.press("Shift+ArrowDown")
    check("u4: Shift+arrows resize without moving", near(box_geometry(page), resized))
    check("u4: move/resize is announced", announced(page, "Tamaño:"))
    page.keyboard.press("Escape")
    check("u4: Esc removes the box and adds no manual entry", page.locator(".draw-box").count() == 0 and page.locator("#manualList li.manual-row").count() == 0)
    check("u4: Esc announces the cancel and keeps draw mode on", announced(page, "Recuadro cancelado") and page.locator("#manualMode").get_attribute("aria-pressed") == "true")
    check("u4: focus returns to the page", page.evaluate("document.activeElement.classList.contains('page-wrap')"))
    page.keyboard.press("Enter")
    page.wait_for_selector(".draw-box")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Alt+ArrowDown")
    page.keyboard.press("Shift+ArrowRight")
    page.keyboard.press("Shift+ArrowDown")
    page.keyboard.press("Enter")
    check("u4: Enter confirms into the manual list", page.locator(".draw-box").count() == 0 and page.locator("#manualList li.manual-row").count() == 1)
    check("u4: confirmation is announced", announced(page, "Tachadura manual agregada"))
    check("u4: confirmed box is rendered as a manual overlay", page.locator(".overlay.manual").count() == 1)
    sent = {}
    page.route("**/redact/**", lambda route: (sent.update(route.request.post_data_json), route.continue_()))
    with page.expect_navigation(url="**/result/**"):
        page.click("#apply")
    manual = sent.get("manual", [])
    check("u4: /redact receives the box with the expected geometry", len(manual) == 1 and manual[0]["page_num"] == 1 and near({"x": manual[0]["x"], "y": manual[0]["y"], "w": manual[0]["width"], "h": manual[0]["height"]}, resized, 0.001))
    check("u4: no console or page errors", page.errors == [])
    page.close()


def mobile_checks(ctx, base: str) -> None:
    page = open_preview(ctx, base)
    page.set_viewport_size({"width": 390, "height": 800})
    page.locator("#manualMode").click()
    r = page.evaluate("""() => {
        const f = document.getElementById('finishDraw').getBoundingClientRect();
        const a = document.querySelector('.apply-box').getBoundingClientRect();
        return { fBottom: f.bottom, aTop: a.top, fVisible: f.width > 0 };
    }""")
    check("u5: finishDraw sits above the apply bar at 390 px", r["fVisible"] and r["fBottom"] <= r["aTop"])
    # UX-r4-3: the apply bar grows with an error; the floating button must keep clear of it.
    page.route("**/redact/**", lambda route: route.abort())
    page.locator("#apply").click()
    expect(page.locator("#applyError")).to_be_visible()
    for width in (390, 360):
        page.set_viewport_size({"width": width, "height": 800})
        page.wait_for_timeout(100)
        check(f"ux4-3: finishDraw stays above the apply bar with an error at {width} px", page.evaluate("document.getElementById('finishDraw').getBoundingClientRect().bottom <= document.querySelector('.apply-box').getBoundingClientRect().top"))
    page.close()


def touch_target_checks(ctx, base: str) -> None:
    """UX-3: on a touch device no interactive element is smaller than 44x44 CSS px."""
    small_js = """() => [...document.querySelectorAll('button, a[href], input, select, textarea')]
        .filter(e => e.offsetParent !== null && !['hidden', 'checkbox', 'radio'].includes(e.type))
        .map(e => { const r = e.getBoundingClientRect(); return `${e.tagName.toLowerCase()}#${e.id}.${e.className} ${Math.round(r.width)}x${Math.round(r.height)}`; })
        .filter(s => { const [w, h] = s.split(' ').pop().split('x').map(Number); return w < 44 || h < 44; })"""
    for width in (390, 360):
        touch = ctx.browser.new_context(locale="es-PY", viewport={"width": width, "height": 800}, has_touch=True, is_mobile=True)
        page = open_preview(touch, base)
        token = page.url.rsplit("/", 1)[1]
        check(f"ux4-3: the list checkboxes are enlarged for touch at {width} px", page.locator(".list input[type=checkbox]").first.evaluate("e => e.getBoundingClientRect().width") >= 20)
        check(f"ux3: the context reports a coarse pointer at {width} px", page.evaluate("matchMedia('(pointer: coarse)').matches"))
        check(f"ux3: no touch target under 44 px on /preview at {width} px", page.evaluate(small_js) == [])
        page.goto(base + "/")
        check(f"ux3: no touch target under 44 px on / at {width} px", page.evaluate(small_js) == [])
        touch.request.post(f"{base}/redact/{token}", data={"disabled_ids": [], "manual": []})
        page.goto(f"{base}/result/{token}")
        check(f"ux3: no touch target under 44 px on /result at {width} px", page.locator("a.btn").count() == 1 and page.evaluate(small_js) == [])
        touch.close()


def step_indicator_checks(ctx, base: str) -> None:
    """ux3-2: the step shows on phones too ("Paso 2 de 3"), without adding header height or a double announcement."""
    page = open_preview(ctx, base)
    visible_js = """() => [...document.querySelectorAll('[aria-current=step]')].filter(e => {
        const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }).map(e => e.textContent.trim())"""
    # Header height with the compact step shown, then with it hidden.
    heights_js = """() => { const h = document.querySelector('header'), s = document.querySelector('.step-compact');
        const shown = h.getBoundingClientRect().height; s.style.display = 'none';
        const hidden = h.getBoundingClientRect().height; s.style.display = ''; return [shown, hidden]; }"""
    page.set_viewport_size({"width": 1280, "height": 900})
    check("ux3-2: at 1280 px the full indicator is the only visible current step", page.evaluate(visible_js) == ["2. Revisar"])
    for width in (390, 360):
        page.set_viewport_size({"width": width, "height": 800})
        shown = page.evaluate(visible_js)
        check(f"ux3-2: at {width} px one visible current step says 'Paso 2 de 3'", len(shown) == 1 and "2 de 3" in shown[0])
        shown_h, hidden_h = page.evaluate(heights_js)
        check(f"ux3-2: the compact step adds no header height at {width} px", shown_h == hidden_h)
    page.close()


def mobile_panel_checks(ctx, base: str) -> None:
    """UX-R2-3: on mobile the page is the only scroller and a link jumps to the document."""
    nested_js = """() => [...document.querySelectorAll('aside *')]
        .filter(e => ['auto', 'scroll'].includes(getComputedStyle(e).overflowY) && e.scrollHeight > e.clientHeight)
        .map(e => e.tagName + '.' + e.className)"""
    for width in (390, 360):
        touch = ctx.browser.new_context(locale="es-PY", viewport={"width": width, "height": 800}, has_touch=True, is_mobile=True)
        page = open_preview(touch, base, corpus_pdf("mixto.pdf"))
        check(f"ux-r2-3: no nested scroller inside the panel at {width} px", page.evaluate(nested_js) == [])
        link = page.locator("aside a[href='#pages']")
        check(f"ux-r2-3: the 'Ir al documento' link is the first thing in the panel at {width} px", link.count() == 1 and link.inner_text() == "Ir al documento" and page.evaluate("document.querySelector('aside').firstElementChild.matches(\"a[href='#pages']\")"))
        check(f"ux-r2-3: the link is at least 44 px tall at {width} px", link.evaluate("e => e.getBoundingClientRect().height") >= 44)
        link.click()
        check(f"ux-r2-3: the link moves focus into the document at {width} px", page.evaluate("document.activeElement.id") == "pages")
        page.keyboard.press("Tab")
        check(f"ux-r2-3: the next Tab lands on the first page at {width} px", page.evaluate("!!document.activeElement.closest('.page-wrap')"))
        touch.close()
    page = open_preview(ctx, base)
    check("ux-r2-3: the link is not displayed at 1280 px", page.locator("aside a[href='#pages']").count() == 1 and not page.locator("aside a[href='#pages']").is_visible())
    page.close()


def upload_in_page(page, base: str, pdf: bytes, name: str) -> None:
    """Upload through the real form, in the same tab: sessionStorage is per tab."""
    page.goto(base + "/")
    page.set_input_files("#file", {"name": name, "mimeType": "application/pdf", "buffer": pdf})
    with page.expect_navigation(url="**/preview/**"):
        page.click("#submitBtn")
    page.wait_for_selector(".overlay")


def scroll_settled(page) -> None:
    """Wait until a smooth scroll has stopped (same position for 5 polls)."""
    last, same = None, 0
    for _ in range(100):
        y = page.evaluate("scrollY")
        same = same + 1 if y == last else 0
        if same == 5:
            return
        last = y
        page.wait_for_timeout(50)


def round_trip_checks(ctx, base: str) -> None:
    """ux5-2: on one column, "Ver" has a way back to its row, and drawing brings a page into view."""
    # Free = between the sticky header and the fixed apply bar.
    free_js = """e => { const r = e.getBoundingClientRect();
        return r.top >= document.querySelector('header').getBoundingClientRect().bottom - 1
            && r.bottom <= document.querySelector('.apply-box').getBoundingClientRect().top + 1; }"""
    page_shown_js = """() => { const top = document.querySelector('header').getBoundingClientRect().bottom;
        const bottom = document.querySelector('.apply-box').getBoundingClientRect().top;
        return Math.max(...[...document.querySelectorAll('.page-wrap')].map(w => { const r = w.getBoundingClientRect();
            return Math.min(r.bottom, bottom) - Math.max(r.top, top); })); }"""
    overlap_js = """() => { const [a, b] = ['backToList', 'finishDraw'].map(id => document.getElementById(id).getBoundingClientRect());
        return a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom; }"""
    for width in (390, 360):
        touch = ctx.browser.new_context(locale="es-PY", viewport={"width": width, "height": 800}, has_touch=True, is_mobile=True)
        page = open_preview(touch, base, corpus_pdf("mixto.pdf"))
        back = page.get_by_role("button", name="Volver a la lista")
        check(f"ux5-2: no way back is offered before 'Ver' at {width} px", back.count() == 0)
        origin = page.locator("#findingsList > .type-group .type-rows > li[data-id] > .goto").last
        origin.tap()
        scroll_settled(page)
        check(f"ux5-2: 'Ver' leaves its row out of view and offers the way back at {width} px", back.count() == 1 and not origin.evaluate(free_js))
        if back.count() == 0:
            touch.close()
            continue
        box = back.bounding_box()
        check(f"ux5-2: the way back is at least 44x44 and clear of the apply bar at {width} px", box["width"] >= 44 and box["height"] >= 44 and back.evaluate(free_js))
        check(f"ux5-2: no horizontal overflow at {width} px", page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth"))
        back.tap()
        scroll_settled(page)
        check(f"ux5-2: going back shows the origin 'Ver' with focus at {width} px", origin.evaluate(free_js) and origin.evaluate("e => e === document.activeElement"))
        check(f"ux5-2: the way back is gone once used at {width} px", back.count() == 0)
        origin.tap()
        scroll_settled(page)
        origin.evaluate("e => e.scrollIntoView({ block: 'center' })")
        scroll_settled(page)
        check(f"ux5-2: scrolling back by hand also removes it at {width} px", back.count() == 0)

        page.evaluate("scrollTo(0, 0)")
        scroll_settled(page)
        check(f"ux5-2: no page is in view from the top of the panel at {width} px", page.evaluate(page_shown_js) <= 0)
        page.locator("#manualMode").tap()
        scroll_settled(page)
        check(f"ux5-2: drawing brings the first page into view at {width} px", page.locator(".page-wrap").first.evaluate("e => e.getBoundingClientRect().top < innerHeight / 2") and page.evaluate(page_shown_js) > 200)
        origin.evaluate("e => e.scrollIntoView({ block: 'center' })")
        origin.tap()
        scroll_settled(page)
        check(f"ux5-2: while drawing, the way back does not cover 'Terminar de dibujar' at {width} px", back.count() == 1 and page.locator("#finishDraw").is_visible() and not page.evaluate(overlap_js) and back.evaluate(free_js))
        page.locator("#finishDraw").tap()
        scroll_settled(page)
        # A page already in view stays where it is.
        page.locator(".page-wrap").first.evaluate("e => e.scrollIntoView({ block: 'end' })")
        scroll_settled(page)
        # Measured on screen, not with scrollY: the drawing hint opens above and scroll anchoring makes up for it.
        top_js = "document.querySelector('.page-wrap').getBoundingClientRect().top"
        top = page.evaluate(top_js)
        page.evaluate("document.getElementById('manualMode').click()")
        scroll_settled(page)
        check(f"ux5-2: drawing does not move a page already in view at {width} px", abs(page.evaluate(top_js) - top) <= 1)
        check(f"ux5-2: no console errors at {width} px", page.errors == [])
        touch.close()
    page = open_preview(ctx, base, corpus_pdf("mixto.pdf"))
    page.locator("#findingsList .goto:visible").last.click()
    scroll_settled(page)
    page.evaluate("scrollTo(0, document.body.scrollHeight)")
    scroll_settled(page)
    check("ux5-2: at 1280 px there is no way-back button", page.get_by_role("button", name="Volver a la lista").count() == 0)
    y = page.evaluate("scrollY")
    page.locator("#manualMode").click()
    scroll_settled(page)
    check("ux5-2: at 1280 px drawing does not scroll", page.evaluate("scrollY") == y)
    page.close()


def restore_checks(ctx, base: str) -> None:
    pdf = corpus_pdf("mixto.pdf")
    # A finding is recognised across uploads by what it is, never by its per-upload id.
    off_js = "findings.filter(f => disabledIds.has(f.id)).map(f => [f.page_num, f.label, f.matched_text, JSON.stringify(f.rects)].join('|')).sort()"
    stored_js = "JSON.stringify(Object.entries(sessionStorage))"
    note_js = "document.getElementById('restoredNote')?.textContent || null"
    page = ctx.new_page()
    page.errors = []
    page.on("console", lambda m: m.type == "error" and page.errors.append(m.text))
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    upload_in_page(page, base, pdf, "mixto.pdf")
    first_token = page.url.rsplit("/", 1)[1]
    default_off = page.evaluate(off_js)
    check("ux-r2-4: a fresh upload shows no restore notice", page.evaluate(note_js) is None and page.evaluate(stored_js) == "[]")
    rows = page.locator("#findingsList li[data-id] input:visible")
    rows.nth(0).uncheck()
    rows.nth(1).uncheck()
    page.locator("#manualMode").click()
    page.locator(".page-wrap").first.focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".draw-box")
    page.keyboard.press("Enter")
    page.keyboard.press("Escape")
    off = page.evaluate(off_js)
    drawn = page.evaluate("manual")
    check("ux-r2-4: two findings are unchecked and one box is drawn", len(off) == len(default_off) + 2 and len(drawn) == 1)
    texts = page.evaluate("findings.map(f => f.matched_text)")
    stored = page.evaluate(stored_js)
    check("ux-r2-4: the review is saved as it changes, before any failure", hashlib.sha256(pdf).hexdigest() in stored)
    check("ux-r2-4: what is saved holds no finding text", len(texts) > 2 and not any(t in stored for t in texts))
    page.route("**/redact/**", lambda route: route.fulfill(status=404, content_type="application/json", body='{"detail": "x"}'))
    page.click("#apply")
    expect(page.locator("#applyError")).to_be_visible()
    check("ux-r2-4: the expired-session message promises the restore", "mismo PDF" in page.locator("#applyError").inner_text())
    page.unroute("**/redact/**")

    upload_in_page(page, base, pdf, "mixto.pdf")
    check("ux-r2-4: the second upload is a new session", page.url.rsplit("/", 1)[1] != first_token)
    check("ux-r2-4: the same two findings come back unchecked", page.evaluate(off_js) == off)
    check("ux-r2-4: their rows and page boxes follow", page.locator("#findingsList li[data-id].disabled").count() == 2 and page.locator(".overlay[aria-checked=false]").count() >= len(off))
    check("ux-r2-4: the manual box comes back", page.evaluate("manual") == drawn and page.locator(".overlay.manual").count() == 1 and page.locator("#manualList li.manual-row").count() == 1)
    check("ux-r2-4: the restore is announced by a visible role=status notice", page.locator("#restoredNote[role=status]").is_visible() and "Recuperamos" in (page.evaluate(note_js) or ""))
    sent = {}
    page.route("**/redact/**", lambda route: (sent.update(route.request.post_data_json), route.continue_()))
    with page.expect_navigation(url="**/result/**"):
        page.click("#apply")
    check("ux-r2-4: /redact receives the restored decisions", len(sent.get("disabled_ids", [])) == len(off) and len(sent.get("manual", [])) == 1)
    check("ux-r2-4: a successful apply clears the saved review", page.evaluate(stored_js) == "[]")

    upload_in_page(page, base, pdf, "mixto.pdf")
    check("ux-r2-4: after the apply the same file starts from the detection again", page.evaluate(note_js) is None and page.evaluate(off_js) == default_off and page.locator(".overlay.manual").count() == 0)
    page.locator("#manualMode").click()
    page.locator(".page-wrap").first.focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".draw-box")
    page.keyboard.press("Enter")
    upload_in_page(page, base, make_pdf(), "mixto.pdf")
    check("ux-r2-4: a file with the same name and other content restores nothing and shows no notice", page.evaluate(note_js) is None and page.locator(".overlay.manual").count() == 0 and page.evaluate(off_js) == [])
    # The identity is the content digest: the same name and size with another digest must not match.
    page.evaluate("() => { const s = JSON.parse(sessionStorage.getItem('anonpdf.review')); s.digest = '0'.repeat(64); sessionStorage.setItem('anonpdf.review', JSON.stringify(s)); }")
    upload_in_page(page, base, pdf, "mixto.pdf")
    check("ux-r2-4: a saved review with another digest is not restored and shows no notice", page.evaluate(note_js) is None and page.locator(".overlay.manual").count() == 0 and page.evaluate(off_js) == default_off)
    # Corrupt or hostile saved data must neither break the page nor reach /redact.
    digest = page.evaluate("fileDigest")
    seed_js = "v => sessionStorage.setItem('anonpdf.review', v)"
    good = {"page_num": 1, "x": 0.1, "y": 0.1, "width": 0.2, "height": 0.1}
    hostile = [
        {"page_num": 1, "x": 1.5, "y": 0.1, "width": 0.2, "height": 0.1},
        {"page_num": 1, "x": -0.1, "y": 0.1, "width": 0.2, "height": 0.1},
        {"page_num": 1, "x": 0.1, "y": 0.1, "width": 0, "height": 0.1},
        {"page_num": 1, "x": None, "y": 0.1, "width": 0.2, "height": 0.1},
        {"page_num": 99, "x": 0.1, "y": 0.1, "width": 0.2, "height": 0.1},
        None,
    ]
    page.evaluate(seed_js, "{not json")
    page.reload()
    page.wait_for_selector(".overlay")
    check("ux-r2-4: invalid saved JSON leaves a working preview with no notice", page.evaluate(note_js) is None and page.evaluate("manual.length") == 0 and page.evaluate(off_js) == default_off)
    page.evaluate(seed_js, json.dumps({"digest": digest, "off": [], "manual": [good] + hostile}))
    page.reload()
    page.wait_for_selector(".overlay")
    check("ux-r2-4: only the valid saved box is restored", page.evaluate("manual") == [good])
    sent = {}
    page.route("**/redact/**", lambda route: (sent.update(route.request.post_data_json), route.continue_()))
    with page.expect_navigation(url="**/result/**"):
        page.click("#apply")
    check("ux-r2-4: nothing invalid is sent to /redact", sent.get("manual") == [good])
    # The intercepted 404 is the only expected console error.
    check("ux-r2-4: no console or page errors", [e for e in page.errors if "404" not in e] == [])
    page.close()

    # Storage that throws (blocked site data) must leave the review working exactly as before.
    blocked = ctx.browser.new_context(locale="es-PY", viewport={"width": 1280, "height": 900})
    blocked.add_init_script("for (const m of ['getItem', 'setItem', 'removeItem']) Storage.prototype[m] = () => { throw new Error('blocked'); };")
    page = open_preview(blocked, base)
    page.locator("#findingsList li[data-id] input:visible").first.uncheck()
    check("ux-r2-4: with storage blocked the toggle still works", page.locator("#findingsList li[data-id].disabled").count() == 1 and page.errors == [])
    page.route("**/redact/**", lambda route: route.fulfill(status=404, content_type="application/json", body='{"detail": "x"}'))
    page.click("#apply")
    expect(page.locator("#applyError")).to_be_visible()
    check("ux-r2-4: with storage blocked the expired message promises nothing", "mismo PDF" not in page.locator("#applyError").inner_text() and [e for e in page.errors if "404" not in e] == [])
    blocked.close()


def retention_checks(ctx, base: str) -> None:
    """Activity on the review keeps the document alive; an abandoned tab does not; /result can delete it."""
    page = open_preview(ctx, base)
    token = page.url.rsplit("/", 1)[1]
    pings = []
    page.on("request", lambda r: "/keepalive/" in r.url and pings.append(r.url))
    page.clock.install()
    page.mouse.move(200, 200)
    page.wait_for_timeout(200)
    check("ttl-ui: activity right after opening sends nothing", pings == [])
    page.clock.run_for(5 * 60 * 1000)
    page.wait_for_timeout(200)
    check("ttl-ui: an abandoned review sends nothing", pings == [])
    page.mouse.move(300, 300)
    page.mouse.move(320, 320)
    page.wait_for_timeout(200)
    check("ttl-ui: activity renews the document, once per minute", pings == [f"{base}/keepalive/{token}"])
    page.clock.run_for(61 * 1000)
    page.keyboard.press("Tab")
    page.wait_for_timeout(200)
    check("ttl-ui: the keyboard counts as activity", len(pings) == 2 and page.errors == [])
    page.close()

    page = open_preview(ctx, base)
    token = page.url.rsplit("/", 1)[1]
    with page.expect_navigation(url="**/result/**"):
        page.click("#apply")
    button = page.get_by_role("button", name="Borrar ahora del servidor", exact=True)
    check("delete-ui: the button is a full touch target", button.count() == 1 and button.bounding_box()["height"] >= 44)
    if button.count() == 1:
        with page.expect_navigation(url="**/?deleted=1"):
            button.click()
        check("delete-ui: the start page confirms it", page.locator("[role=status]").filter(has_text="Borramos del servidor").is_visible())
        check("delete-ui: the document is gone", ctx.request.get(f"{base}/download/{token}").status == 404 and page.errors == [])
    page.close()


def result_checks(ctx, base: str) -> None:
    """UX-6: /result states the post-redaction check; the check mark is decorative; no language line."""
    page = open_preview(ctx, base)
    token = page.url.rsplit("/", 1)[1]
    ctx.request.post(f"{base}/redact/{token}", data={"disabled_ids": [], "manual": []})
    page.goto(f"{base}/result/{token}")
    line = page.locator("p.verify")
    det = page.locator("details.verify-detail")
    check("ux6: /result states the post-redaction verification in a short line", line.count() == 1 and "volvió a leer" in line.inner_text() and len(line.inner_text()) <= 120)
    check("ux6: the verification detail is a closed <details>", det.count() == 1 and det.get_attribute("open") is None)
    note = page.locator("p.verify-note")
    check("ux3-1: the image caveat is visible with the detail closed, in a short line", note.count() == 1 and note.is_visible() and "imágenes" in page.locator("main").inner_text() and len(note.inner_text()) <= 100)
    detail = det.text_content()
    check("ux6: the detail states both length limits and the image caveat", all(w in detail for w in ("4 caracteres", "6 o más", "estructura interna", "no analiza el contenido de las imágenes")))
    check("ux6: the length limits and the caveat are hidden while closed", not det.locator("p").is_visible() and "6 o más" not in line.inner_text())
    check("ux6: the details summary is 44 px tall", det.locator("summary").evaluate("e => e.getBoundingClientRect().height") >= 44)
    det.locator("summary").focus()
    check("ux6: the details summary has a visible focus outline", det.locator("summary").evaluate("e => getComputedStyle(e).outlineStyle") != "none")
    imgs = page.locator(".pages img")
    check("rp-ui: /result shows one redacted page image per page, below the download button", imgs.count() == 1 and imgs.first.get_attribute("alt") == "Página 1 de 1 del PDF resultante" and imgs.first.evaluate("e => e.getBoundingClientRect().top") > page.locator("a.btn").evaluate("e => e.getBoundingClientRect().bottom"))
    imgs.first.scroll_into_view_if_needed()
    expect(imgs.first).to_have_js_property("complete", True)
    check("rp-ui: the redacted page image loads", imgs.first.evaluate("e => e.naturalWidth") > 0)
    for width in (390, 360):
        page.set_viewport_size({"width": width, "height": 800})
        check(f"rp-ui: no horizontal overflow on /result at {width} px", page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth"))
    page.set_viewport_size({"width": 1280, "height": 900})
    check("ux6: the check mark is aria-hidden and not in the h1 accessible name", page.get_by_role("heading", name="Listo, tu PDF está anonimizado", exact=True).count() == 1)
    check("ux6: the unexplained document-language line is gone", "Documento en" not in page.locator("main").inner_text())
    # Keeping every finding leaves nothing to re-check, so the page must not claim a check that did not run.
    page.close()
    page = open_preview(ctx, base)
    token = page.url.rsplit("/", 1)[1]
    ctx.request.post(f"{base}/redact/{token}", data={"disabled_ids": page.evaluate("() => findings.map(f => f.id)"), "manual": []})
    page.goto(f"{base}/result/{token}")
    check("ux6: no verification line nor detail when the post-check did not run", page.locator("p.verify").count() == 0 and page.locator("details.verify-detail").count() == 0 and page.locator("a.btn").count() == 1)
    page.close()


def type_group_checks(ctx, base: str) -> None:
    """UX-5: the findings list is grouped by type; each type has a count and a checkbox for all its rows."""
    page = open_preview(ctx, base, corpus_pdf("mixto.pdf"))
    # Expected grouping, derived from the data the page received: label -> finding ids, in order of first appearance.
    expected = page.evaluate("""() => {
        const out = {};
        findings.filter(f => f.kind === 'text').forEach(f => (out[f.label] ||= []).push(f.id));
        return Object.entries(out);
    }""")
    total = sum(len(ids) for _, ids in expected)
    dom = page.evaluate("""() => [...document.querySelectorAll('#findingsList li.type-group')].map(g => ({
        type: g.dataset.type,
        head: g.querySelector('.type-head').innerText,
        name: g.querySelector('.type-check').getAttribute('aria-label'),
        ids: [...g.querySelectorAll('li[data-id]')].map(li => li.dataset.id).sort(),
    }))""")
    check("ux5: one group per type, in order of first appearance", len(expected) > 1 and [g["type"] for g in dom] == [label for label, _ in expected])
    check("ux5: every row sits in the group of its type", [g["ids"] for g in dom] == [sorted(ids) for _, ids in expected] and page.locator("#findingsList li[data-id]").count() == total)
    check("ux5: each header shows the type and its count", all(label in g["head"] and f"{len(ids)} de {len(ids)}" in g["head"] for g, (label, ids) in zip(dom, expected)))
    check("ux5: each group checkbox is named with the type and its count", all(g["name"] == f"{label}, {len(ids)} {'dato' if len(ids) == 1 else 'datos'}" for g, (label, ids) in zip(dom, expected)))
    check("ux5: each group is exposed as a named group", all(page.get_by_role("group", name=label, exact=True).count() == 1 for label, _ in expected))

    label, ids = max(expected, key=lambda e: len(e[1]))
    group = page.locator(f'#findingsList li.type-group[data-type="{label}"]')
    box, rows, summary = group.locator(".type-check"), group.locator("li[data-id] input"), page.locator("#applySummary")
    state = lambda: box.evaluate("b => b.indeterminate ? 'mixed' : b.checked ? 'on' : 'off'")
    rows_on = lambda: rows.evaluate_all("els => els.filter(e => e.checked).length")
    removes = lambda n: summary.inner_text().startswith(f"Se eliminarán {n} dato")
    check("ux5: the picked type has several rows, all checked", len(ids) > 1 and state() == "on" and rows_on() == len(ids) and removes(total))
    box.uncheck()
    check("ux5: the group checkbox unchecks every row of its type", state() == "off" and rows_on() == 0)
    check("ux5: the summary drops by the group size", removes(total - len(ids)))
    check("ux5: the page boxes of the type follow", page.evaluate("ids => ids.every(id => [...document.querySelectorAll(`.overlay[data-id=\"${id}\"]`)].every(o => o.getAttribute('aria-checked') === 'false'))", ids))
    check("ux5: the group change is announced", announced(page, f"{label}:") and announced(page, f"{total - len(ids)} de {total} marcados"))
    check("ux5: the other groups are untouched", page.locator("#findingsList .type-check:checked").count() == len(expected) - 1)
    rows.first.evaluate("e => e.click()")
    check("ux5: one checked row makes the group checkbox mixed", state() == "mixed" and f"1 de {len(ids)}" in group.locator(".type-head").inner_text())
    box.check()
    check("ux5: a mixed group checkbox checks every row", state() == "on" and rows_on() == len(ids) and removes(total))
    page.locator(f'.overlay[data-id="{ids[0]}"]').first.evaluate("e => e.click()")
    check("ux5: a page box updates its group checkbox", state() == "mixed" and removes(total - 1))
    page.locator("#deselectAll").click()
    check("ux5: 'Desmarcar todo' unchecks every group checkbox", page.evaluate("[...document.querySelectorAll('.type-check')].every(b => !b.checked && !b.indeterminate)"))
    page.locator("#selectAll").click()
    check("ux5: 'Marcar todo' checks every group checkbox", page.evaluate("[...document.querySelectorAll('.type-check')].every(b => b.checked && !b.indeterminate)") and removes(total))
    check("ux5: no console or page errors", page.errors == [])
    page.close()


def undo_checks(ctx, base: str) -> None:
    """UX6-2: a bulk change can be undone and never costs the row-by-row decisions."""
    page = open_preview(ctx, base, corpus_pdf("mixto.pdf"))
    undo = page.locator("#undoBulk")
    check("ux6-2: the undo button exists", undo.count() == 1)
    if undo.count() == 0:
        page.close()
        return
    marked = lambda: page.evaluate("findings.filter(f => f.kind === 'text' && !disabledIds.has(f.id)).map(findingKey)")
    focused = lambda selector: page.evaluate("s => document.activeElement.matches(s)", selector)
    rows = page.locator("#findingsList li[data-id] input")
    total = len(marked())
    check("ux6-2: no undo is offered before a bulk change", undo.is_hidden())
    for i in (0, total - 1):
        rows.nth(i).evaluate("e => e.click()")
    chosen = marked()
    check("ux6-2: a single row change offers no undo", len(chosen) == total - 2 and undo.is_hidden())

    page.locator("#deselectAll").click()
    check("ux6-2: 'Desmarcar todo' is announced", announced(page, f"0 de {total} marcados"))
    check("ux6-2: 'Desmarcar todo' offers the undo", marked() == [] and undo.is_visible())
    page.keyboard.press("Tab")
    check("ux6-2: the undo is the next Tab stop", focused("#undoBulk"))
    page.keyboard.press("Enter")
    check("ux6-2: undo restores the exact selection", marked() == chosen and undo.is_hidden())
    check("ux6-2: undo is announced", announced(page, f"Cambio deshecho. {len(chosen)} de {total} marcados"))
    check("ux6-2: undo returns the focus to the control that made the change", focused("#deselectAll"))
    page.reload()
    page.wait_for_selector(".overlay")
    check("ux6-2: the undone selection survives a reload", marked() == chosen)

    # Two bulk changes in a row: the first one is still reachable.
    page.locator("#deselectAll").click()
    page.locator("#selectAll").click()
    check("ux6-2: 'Marcar todo' is announced", announced(page, f"{total} de {total} marcados") and len(marked()) == total)
    page.locator("#selectAll").click()
    undo.click()
    check("ux6-2: undo steps back one bulk change at a time", marked() == [] and undo.is_visible())
    undo.click()
    check("ux6-2: the second undo reaches the original selection", marked() == chosen and undo.is_hidden())

    # A row decided after the bulk change keeps that decision.
    page.locator("#deselectAll").click()
    rows.nth(0).evaluate("e => e.click()")
    first = page.evaluate("findingKey(findings.find(f => f.id === document.querySelector('#findingsList li[data-id]').dataset.id))")
    undo.click()
    check("ux6-2: undo keeps a row decided after the bulk change", sorted(marked()) == sorted([*chosen, first]))
    rows.nth(0).evaluate("e => e.click()")

    for name, selector in (("type", ".type-check"), ("group", ".group-check")):
        box = page.locator(selector).first
        if not box.count():
            continue
        box.click()
        check(f"ux6-2: the {name} change offers the undo next to its checkbox", marked() != chosen and box.evaluate("e => e.closest('.type-head, .group-head').contains(document.getElementById('undoBulk'))"))
        page.keyboard.press("Tab")
        while not focused("#undoBulk") and focused(".toggle-occ"):
            page.keyboard.press("Tab")
        check(f"ux6-2: the undo of a {name} change is reachable by keyboard", focused("#undoBulk"))
        page.keyboard.press("Enter")
        check(f"ux6-2: undo restores the selection before the {name} change", marked() == chosen and focused(selector))
    check("ux6-2: no console or page errors", page.errors == [])
    page.close()

    # Same value twice, so there is a group of occurrences to toggle.
    doc = pymupdf.open()
    for _ in range(2):
        doc.new_page().insert_text((72, 72), "Mail: ana@example.com", fontsize=11)
    for width in (390, 360):
        touch = ctx.browser.new_context(locale="es-PY", viewport={"width": width, "height": 800}, has_touch=True, is_mobile=True)
        page = open_preview(touch, base, doc.tobytes())
        for selector in ("#deselectAll", ".type-check", ".group-check"):
            page.locator(selector).first.click()
            size = page.locator("#undoBulk").bounding_box()
            check(f"ux6-2: the undo after {selector} is at least 44 px at {width} px", size is not None and size["width"] >= 44 and size["height"] >= 44)
            check(f"ux6-2: no sideways scroll with the undo after {selector} at {width} px", page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth"))
        page.locator("#undoBulk").click()
        check(f"ux6-2: undo of a group change works at {width} px", page.evaluate("disabledIds.size") == 0)
        touch.close()


def tab_stops(page) -> list[str]:
    """Press Tab from the top of the document until focus leaves it; 'box' for a page box, 'panel' for anything else."""
    page.evaluate("() => { document.activeElement.blur(); window.__stops = []; }")
    for _ in range(200):
        page.keyboard.press("Tab")
        if page.evaluate("""() => {
            const a = document.activeElement;
            if (a === document.body || window.__stops.includes(a)) return true;
            window.__stops.push(a);
            return false;
        }"""):
            break
    return page.evaluate("() => window.__stops.map(e => e.classList.contains('overlay') ? 'box' : 'panel')")


def roving_checks(ctx, base: str) -> None:
    """UX-7: one Tab stop per page; arrows move between the boxes of a page and every box still toggles."""
    page = open_preview(ctx, base, corpus_pdf("mixto.pdf"))
    per_page = page.evaluate("() => [...document.querySelectorAll('.page-wrap')].map(w => [...w.querySelectorAll('.overlay')].map(o => o.dataset.key)).filter(keys => keys.length)")
    controls = page.evaluate("() => [...document.querySelectorAll('button, input, a[href]')].filter(e => e.offsetParent !== null).length")
    stops = tab_stops(page)
    print(f"     tab stops: {len(stops)} = {stops.count('panel')} panel + {stops.count('box')} boxes ({sum(map(len, per_page))} boxes on {len(per_page)} pages)")
    check("ux7: the document has more boxes than pages", sum(map(len, per_page)) > len(per_page) > 0)
    check("ux7: one Tab stop per page with boxes", stops.count("box") == len(per_page))
    check("ux7: the remaining Tab stops are the visible controls outside the pages", stops.count("panel") == controls)

    focused = lambda: page.evaluate("() => { const a = document.activeElement; return a.classList.contains('overlay') ? [a.dataset.key, a.getAttribute('aria-checked')] : null; }")
    one_stop_each = lambda: page.evaluate("() => [...document.querySelectorAll('.page-wrap')].every(w => !w.querySelector('.overlay') || w.querySelectorAll('.overlay[tabindex=\"0\"]').length === 1)")
    check("ux7: Tab reaches the first box of the first page", tab_to(page, ".overlay") and focused()[0] == per_page[0][0])
    visited, toggled = [], True
    for n, keys in enumerate(per_page):
        for i in range(len(keys)):
            key, before = focused() or (None, None)
            visited.append(key)
            page.keyboard.press("Space")
            # Same box, opposite state: the toggle worked and focus survived the re-render.
            toggled = toggled and focused() == [key, "false" if before == "true" else "true"]
            if i < len(keys) - 1:
                page.keyboard.press("ArrowRight" if i % 2 else "ArrowDown")
        if n < len(per_page) - 1:
            page.keyboard.press("Tab")
    check("ux7: arrows and Tab walk every box of every page in order", visited == [k for keys in per_page for k in keys])
    check("ux7: Space toggles every box and keeps focus on it", toggled)
    check("ux7: the last box of the last page is focused and is that page's Tab stop", focused()[0] == per_page[-1][-1] and page.evaluate("document.activeElement.tabIndex") == 0 and one_stop_each())
    last = per_page[-1]
    page.keyboard.press("ArrowRight")
    check("ux7: ArrowRight stops at the last box", focused()[0] == last[-1])
    page.keyboard.press("Home")
    check("ux7: Home goes to the first box of the page", focused()[0] == last[0])
    page.keyboard.press("ArrowLeft")
    check("ux7: ArrowLeft stops at the first box", focused()[0] == last[0])
    page.keyboard.press("End")
    page.keyboard.press("ArrowUp")
    check("ux7: End then ArrowUp lands on the box before the last", focused()[0] == last[-2])
    page.keyboard.press("Enter")
    check("ux7: Enter toggles too", focused()[0] == last[-2] and one_stop_each())
    check("ux7: no console or page errors", page.errors == [])
    page.close()

    # Two pages: two Tab stops, and Tab goes from one page to the next.
    doc = pymupdf.open()
    for mail in ("ana@example.com", "luis@example.com"):
        doc.new_page().insert_text((72, 72), f"Mail: {mail}", fontsize=11)
    page = open_preview(ctx, base, doc.tobytes())
    check("ux7: a two-page document has two box Tab stops", page.locator(".page-wrap").count() == 2 and tab_stops(page).count("box") == 2)
    tab_to(page, ".overlay")
    page.keyboard.press("Tab")
    check("ux7: Tab moves from the box of page 1 to the box of page 2", page.evaluate("document.activeElement.matches('.page-wrap[data-page=\"2\"] .overlay')"))

    # Removing the box that holds the Tab stop must hand it to another box of the page.
    page.locator("#manualMode").click()
    tab_to(page, ".page-wrap")
    page.keyboard.press("Enter")
    page.wait_for_selector(".draw-box")
    page.keyboard.press("Enter")
    page.locator("#manualMode").click()
    page.locator(".overlay.manual").focus()
    first = page.locator('.page-wrap[data-page="1"]')
    check("ux7: a focused manual box takes the page's Tab stop", first.locator('.overlay[tabindex="0"]').count() == 1 and first.locator('.overlay.manual[tabindex="0"]').count() == 1)
    page.keyboard.press("Enter")
    check("ux7: removing it hands the Tab stop to another box", page.locator(".overlay.manual").count() == 0 and first.locator('.overlay[tabindex="0"]').count() == 1)
    check("ux7: the page is still reachable with Tab", tab_to(page, ".overlay"))
    check("ux7: no console or page errors after removing a box", page.errors == [])
    page.close()


def page_image_checks(ctx, base: str) -> None:
    """UX-9: a page's boxes appear only once its image has loaded (or failed), never over a blank page."""
    r = ctx.request.post(base + "/upload", multipart={"file": {"name": "u.pdf", "mimeType": "application/pdf", "buffer": make_pdf()}}, max_redirects=0)
    page = ctx.new_page()
    held = []
    page.route("**/page/*/*", lambda route: held.append(route))
    page.goto(base + r.headers["location"], wait_until="domcontentloaded")
    page.wait_for_selector(".overlay", state="attached")
    check("ux9: the page image request is held", page.evaluate("document.querySelector('.page-wrap img').complete") is False)
    first = page.locator(".overlay").first
    check("ux9: boxes are not visible while the page image has not loaded", first.evaluate("el => getComputedStyle(el).opacity") == "0")
    # A lazy image far down the document has not loaded either: its boxes must stay in the Tab order.
    first.focus()
    check("ux9: a box stays focusable while its page image has not loaded", first.evaluate("el => el === document.activeElement"))
    held[0].continue_()
    expect(page.locator(".page-wrap img")).to_have_js_property("complete", True)
    expect(first).to_have_css("opacity", "1")
    check("ux9: boxes become visible once the image has loaded", first.evaluate("el => getComputedStyle(el).opacity") == "1")
    check("ux9: keyboard access works after the load", tab_to(page, ".overlay"))
    page.close()

    # A failed image must not leave the findings unreachable: the boxes show anyway.
    page = ctx.new_page()
    page.route("**/page/*/*", lambda route: route.abort())
    page.goto(base + r.headers["location"], wait_until="domcontentloaded")
    page.wait_for_selector(".overlay", state="attached")
    try:
        expect(page.locator(".overlay").first).to_have_css("opacity", "1", timeout=3000)
        shown = True
    except Exception:
        shown = False
    check("ux9: boxes still show when the page image fails to load", shown)
    page.close()

    # A cached image is already complete when the script runs: no load event will come.
    page = open_preview(ctx, base)
    page.reload(wait_until="domcontentloaded")
    page.wait_for_selector(".overlay", state="attached")
    try:
        expect(page.locator(".overlay").first).to_have_css("opacity", "1", timeout=3000)
        shown = True
    except Exception:
        shown = False
    check("ux9: boxes show over an already-loaded image", shown)
    page.close()


def help_text_checks(ctx, base: str) -> None:
    """UX-10: the detected types are a list, and the drawing hint shows keyboard instructions only to keyboard users."""
    page = ctx.new_page()
    page.goto(base + "/")
    items = page.locator("ul.detects li").all_inner_texts()
    check("ux10: the detected types on / are a list", len(items) >= 10 and all(len(i) < 40 for i in items))
    check("ux10: the list names the types the paragraph used to", all(any(w in " ".join(items).lower() for w in ws) for ws in (["nombre"], ["ubicaci"], ["organizaci"], ["email"], ["tel"], ["tarjeta"], ["cuenta"], ["cédula"], ["ruc"], ["ssn"], ["ip"], ["nacimiento"])))
    check("ux10: the intro note no longer enumerates the types", "Se detectan nombres" not in page.locator("body").inner_text())
    page.close()

    page = open_preview(ctx, base)
    page.locator("#manualMode").click()
    hint = page.locator("#manualHint").inner_text()
    check("ux10: a fine pointer sees the drawing hint and the keyboard instructions", "Arrastrá" in hint and "Tab hasta una página" in hint and page.locator("#manualHint .kbd-only").count() >= 1)
    page.close()

    touch = ctx.browser.new_context(locale="es-PY", viewport={"width": 390, "height": 800}, has_touch=True, is_mobile=True)
    page = open_preview(touch, base)
    page.locator("#manualMode").click()
    hint = page.locator("#manualHint").inner_text()
    check("ux10: a coarse pointer sees the drawing hint", "Arrastrá" in hint and "Terminar de dibujar" in hint)
    check("ux10: a coarse pointer sees no keyboard instructions in the drawing hint", not re.search(r"Tab|Enter|Esc|Shift|Alt|flechas|teclado", hint))
    page.close()
    touch.close()


def emitted_labels() -> list[str]:
    """Every finding label the detectors can emit, read from the sources so a new type cannot skip the palette."""
    patterns = {
        "pii.py": r'(?:add\(|Match\(|^    \()"([^"]+)"',
        "ner.py": r'^\s+"[A-Z_]+": "([^"]+)",$',
        "redactor.py": r'^IMAGE_LABEL = "([^"]+)"',
    }
    labels: set[str] = set()
    for name, pattern in patterns.items():
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            found = re.findall(pattern, f.read(), re.M)
        if not found:
            sys.exit(f"no finding labels found in {name}")
        labels.update(found)
    return sorted(labels)


def contrast(fg: str, bg: str) -> float:
    """WCAG contrast ratio between two computed `rgb(r, g, b)` colours."""
    def luminance(css: str) -> float:
        channels = [int(v) / 255 for v in re.findall(r"\d+", css)[:3]]
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b
    hi, lo = sorted((luminance(fg), luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def palette_checks(ctx, base: str) -> None:
    """UX-2: every data type gets its own hue, far enough from the others to tell boxes and chips apart."""
    page = open_preview(ctx, base)
    labels = emitted_labels()
    painted = page.evaluate("""labels => [...labels, 'Unknown type'].map(label => {
        const chip = document.createElement('span');
        chip.className = 'chip';
        chip.dataset.label = label;
        document.body.appendChild(chip);
        const neutral = getComputedStyle(chip).backgroundColor;
        paintChip(chip);
        const cs = getComputedStyle(chip);
        const out = { hue: labelHue(label) ?? null, fg: cs.color, bg: cs.backgroundColor, neutral };
        chip.remove();
        return out;
    })""", labels)
    unknown = painted.pop()
    hues = [p["hue"] for p in painted]
    gaps = [min(abs(a - b), 360 - abs(a - b)) for i, a in enumerate(hues) for b in hues[i + 1:]] if None not in hues else [0]
    check(f"ux2: the {len(labels)} emitted labels all have a hue and no pair is closer than 20 degrees", min(gaps) >= 20)
    check("ux2: chip text keeps 4.5:1 contrast on every label colour", all(contrast(p["fg"], p["bg"]) >= 4.5 for p in painted))
    off = page.evaluate("""labels => labels.map(label => {
        const row = document.createElement('li');
        row.className = 'disabled';
        row.innerHTML = '<span class="chip"></span>';
        const chip = row.firstChild;
        chip.dataset.label = label;
        document.getElementById('findingsList').appendChild(row);
        paintChip(chip);
        const cs = getComputedStyle(chip);
        const clear = cs.backgroundColor === 'rgba(0, 0, 0, 0)';
        const out = { fg: cs.color, bg: clear ? getComputedStyle(document.querySelector('aside')).backgroundColor : cs.backgroundColor, opacity: cs.opacity };
        row.remove();
        return out;
    })""", labels)
    check("ux4-3: the chip of an unmarked value keeps 4.5:1 contrast", all(p["opacity"] == "1" and contrast(p["fg"], p["bg"]) >= 4.5 for p in off))
    check("ux2: an unknown label keeps the neutral chip", unknown["hue"] is None and unknown["bg"] == unknown["neutral"])
    check("ux2: no console or page errors", page.errors == [])
    page.close()


def index_checks(ctx, base: str) -> None:
    """UX-1: the landing page promises what the server does, not local processing."""
    page = ctx.new_page()
    page.goto(base + "/")
    body = page.locator("body").inner_text()
    sub = page.locator("p.sub").inner_text()
    check("ux1: landing page does not claim local processing", "computadora" not in body and "local" not in body.lower())
    check("ux1: landing page states where the PDF is processed and for how long it is kept", "en el servidor de AnonPDF" in sub and "solo en memoria" in sub and "15 minutos después del último uso" in sub)
    password = page.get_by_label("Contraseña del PDF")
    check("pw: the password field is masked and optional", password.get_attribute("type") == "password" and password.get_attribute("required") is None)
    page.close()


def index_help_checks(ctx, base: str) -> None:
    """UX help: the landing page explains the flow and what detection can miss, on demand."""
    page = ctx.new_page()
    page.goto(base + "/")
    help_box = page.locator("details.help")
    check("ux-help: the landing page has one collapsed help disclosure", help_box.count() == 1 and help_box.evaluate("d => d.open") is False)
    check("ux-help: the help text is not rendered while collapsed", "no garantiza" not in page.locator("body").inner_text())
    check("ux-help: the help summary is reachable with Tab", tab_to(page, "details.help > summary"))
    page.keyboard.press("Enter")
    text = help_box.inner_text()
    check("ux-help: Enter opens the help", help_box.evaluate("d => d.open") is True)
    check("ux-help: the help lists the three steps of the flow", help_box.locator("ol > li").count() == 3)
    check("ux-help: the help says what can be missed and that the result must be read", "dentro de imágenes" in text and "texto ilegible" in text and "no garantiza" in text)
    check("ux-help: the help does not claim local processing", "local" not in text.lower() and "computadora" not in text)
    page.close()
    for width in (390, 360):
        touch = ctx.browser.new_context(locale="es-PY", viewport={"width": width, "height": 800}, has_touch=True, is_mobile=True)
        page = touch.new_page()
        page.goto(base + "/")
        summary = page.locator("details.help > summary")
        check(f"ux-help: the help summary is at least 44 px tall at {width} px", summary.evaluate("e => e.getBoundingClientRect().height") >= 44)
        summary.click()
        check(f"ux-help: the open help does not overflow at {width} px", page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth"))
        touch.close()


def perceivable_text(page) -> str:
    """Everything a user can read or hear on the page: text, status regions, title, aria-label, alt, title attrs."""
    return page.evaluate("""() => [
        document.title, document.body.innerText,
        ...[...document.querySelectorAll('[role=status],[role=alert]')].map(e => e.textContent),
        ...[...document.querySelectorAll('[title],[aria-label],[alt],[placeholder]')].flatMap(
            e => ['title', 'aria-label', 'alt', 'placeholder'].map(a => e.getAttribute(a) || '')),
    ].join('\\n')""")


def kept_findings_checks(ctx, base: str) -> None:
    """UX-r4-1: /result says how many detected values were kept; the button says when nothing is removed."""
    def result_page(pdf: bytes, off_js: str):
        page = open_preview(ctx, base, pdf)
        token = page.url.rsplit("/", 1)[1]
        ctx.request.post(f"{base}/redact/{token}", data={"disabled_ids": page.evaluate(off_js), "manual": []})
        page.goto(f"{base}/result/{token}")
        return page, token

    doc = pymupdf.open(stream=make_pdf(), filetype="pdf")
    doc[0].insert_text((72, 200), "Contacto: beto@example.com", fontsize=11)
    doc[0].insert_image((72, 300, 172, 400), pixmap=pymupdf.Pixmap(pymupdf.csRGB, (0, 0, 20, 20), False))
    pdf = doc.tobytes()

    page, token = result_page(pdf, "() => findings.filter(f => f.kind === 'image').map(f => f.id)")
    check("ux4-1: no kept line when only the image was unmarked", page.locator("a.btn").count() == 1 and page.locator("p.kept").count() == 0)
    check("ux6-1: with no detected text kept the result is still announced as anonymized", page.get_by_role("heading", name="Listo, tu PDF está anonimizado", exact=True).count() == 1 and page.locator("a.btn").inner_text() == "Descargar PDF anonimizado")
    check("ux6-1: with no detected text kept the file name is unchanged", ctx.request.get(f"{base}/download/{token}").headers["content-disposition"] == 'attachment; filename="documento_anonimo.pdf"')
    page.close()
    page, token = result_page(pdf, "() => findings.filter(f => f.kind === 'image' || f.matched_text.startsWith('ana')).map(f => f.id)")
    line = page.locator("p.kept")
    check("ux4-1: one kept value is stated in singular", line.count() == 1 and "1 dato detectado se conservó" in line.inner_text())
    check("ux4-1: the kept line links to the review", line.count() == 1 and line.locator("a").get_attribute("href") == f"/preview/{token}")
    # UX-r6-1: a partial removal must not be presented as an anonymized file.
    check("ux6-1: a partial result says so in the heading", page.locator("h1").inner_text() == "Se eliminó solo una parte de los datos")
    check("ux6-1: a partial result says what the download still holds", page.locator("a.btn").inner_text() == "Descargar con 1 dato conservado")
    check("ux6-1: a partial result never says anonymized nor shows the check mark", "nonimizado" not in page.locator("main").inner_text() and "✔" not in page.locator("main").inner_text())
    check("ux6-1: the kept data is a highlighted notice", line.evaluate("e => getComputedStyle(e).backgroundColor") != "rgba(0, 0, 0, 0)")
    check("ux6-1: a partial result has a neutral file name", ctx.request.get(f"{base}/download/{token}").headers["content-disposition"] == 'attachment; filename="documento_parcial.pdf"')
    mobile = ctx.browser.new_context(locale="es-PY", viewport={"width": 390, "height": 800}, has_touch=True, is_mobile=True)
    phone = mobile.new_page()
    phone.goto(f"{base}/result/{token}")
    for width in (390, 360):
        phone.set_viewport_size({"width": width, "height": 800})
        check(f"ux6-1: the partial notice fits and its link is 44 px tall at {width} px", phone.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth && document.querySelector('p.kept a').getBoundingClientRect().height >= 44"))
    mobile.close()
    page.close()
    page, token = result_page(pdf, "() => findings.map(f => f.id)")
    check("ux4-1: several kept values are stated in plural", page.locator("p.kept").count() == 1 and "2 datos detectados se conservaron" in page.locator("p.kept").inner_text())
    # UX-r4-3: a file with nothing removed must not be presented as an anonymized one.
    check("ux4-3: with nothing removed the heading says so", page.locator("h1").inner_text() == "No se eliminó ningún dato")
    check("ux4-3: with nothing removed the download does not say anonymized", page.locator("a.btn").inner_text() == "Descargar sin eliminar datos" and "nonimizado" not in page.locator("main").inner_text())
    check("ux4-3: with nothing removed the file name says so", ctx.request.get(f"{base}/download/{token}").headers["content-disposition"] == 'attachment; filename="documento_sin_anonimizar.pdf"')
    page.close()
    mobile = ctx.browser.new_context(locale="es-PY", viewport={"width": 390, "height": 800}, has_touch=True, is_mobile=True)
    page = mobile.new_page()
    page.goto(f"{base}/result/{token}")
    for width in (390, 360):
        page.set_viewport_size({"width": width, "height": 800})
        check(f"ux4-1: the kept line fits and its link is 44 px tall at {width} px", page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth && document.querySelector('p.kept a')?.getBoundingClientRect().height >= 44"))
    mobile.close()

    default, nothing = "Eliminar los datos marcados", "Descargar sin eliminar datos"
    page = open_preview(ctx, base, pdf)
    apply = page.locator("#apply")
    check("ux4-1: the button keeps its text while something is marked", apply.inner_text() == default)
    page.click("#deselectAll")
    check("ux4-1: with nothing marked the button says so", apply.inner_text() == nothing)
    page.locator("li[data-id] input:visible").last.check()  # the image row
    check("ux4-1: marking only an image restores the text", page.evaluate("findings.filter(f => !disabledIds.has(f.id)).map(f => f.kind)") == ["image"] and apply.inner_text() == default)
    check("ux4-3: the summary agrees in number with a single item", page.locator("#applySummary").inner_text() == "Se eliminará 1 imagen.")
    page.locator("li[data-id] input:visible").last.uncheck()
    page.locator("#manualMode").click()
    page.locator(".page-wrap").first.focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".draw-box")
    page.keyboard.press("Enter")
    check("ux4-1: drawing a box restores the text", page.evaluate("manual.length") == 1 and apply.inner_text() == default)
    page.locator("#manualList .remove").click()
    check("ux4-1: removing the box changes it back", apply.inner_text() == nothing)
    page.route("**/redact/**", lambda route: route.fulfill(status=500, content_type="application/json", body="{}"))
    apply.click()
    expect(page.locator("#applyError")).to_be_visible()
    check("ux4-1: a failed apply restores the text that matches the selection", apply.inner_text() == nothing)
    page.unroute("**/redact/**")
    page.route("**/redact/**", lambda route: None)  # hold the request to read the busy state
    apply.click()
    check("ux4-1: the busy state does not claim a removal", apply.inner_text() == "Preparando…" and announced(page, "Preparando"))
    page.locator("li[data-id] input:visible").first.check()
    check("ux4-1: a change while busy leaves the busy text", apply.inner_text() == "Preparando…")
    page.close()


def statement_result_checks(ctx, base: str) -> None:
    """UX-r4-2: in statement mode the PDF is the only primary action and the notice is not a warning."""
    pdf = layout_a().pdf
    page = open_preview(ctx, base, pdf() if callable(pdf) else pdf)
    token = page.url.rsplit("/", 1)[1]
    note = page.get_by_text("Detectamos un extracto de tarjeta")
    colours = note.evaluate("e => { const c = getComputedStyle(e); return [c.color, c.backgroundColor]; }")
    check("ux4-2: the statement notice is not styled as a warning", note.evaluate("e => e.closest('.warning') === null"))
    check("ux4-2: the statement notice has its own background and 4.5:1 contrast", not colours[1].startswith("rgba") and contrast(*colours) >= 4.5)
    ctx.request.post(f"{base}/redact/{token}", data={"disabled_ids": [], "manual": []})
    page.goto(f"{base}/result/{token}")
    primary = page.locator("a.btn")
    check("ux4-2: the PDF is the only primary action", primary.count() == 1 and primary.get_attribute("href") == f"/download/{token}")
    group = page.get_by_role("group", name="Para planilla de cálculo")
    links = group.locator("a")
    names = links.all_inner_texts()
    check("ux4-2: the CSV files sit in their own group with short names", len(names) == 2 and re.fullmatch(r"Movimientos \([1-9]\d*\)", names[0]) is not None and names[1] == "Resumen")
    hrefs = links.evaluate_all("els => els.map(e => e.getAttribute('href'))")
    check("ux4-2: both CSV files still download", hrefs == [f"/download/{token}/movimientos.csv", f"/download/{token}/resumen.csv"]
          and all(ctx.request.get(base + h).headers["content-type"].startswith("text/csv") for h in hrefs))
    one_line = "els => els.length === 2 && els.every(e => { const r = document.createRange(); r.selectNodeContents(e); return r.getClientRects().length === 1; })"
    check("ux4-2: each CSV link takes one line at 1280 px", links.evaluate_all(one_line))
    page.close()
    mobile = ctx.browser.new_context(locale="es-PY", viewport={"width": 390, "height": 800}, has_touch=True, is_mobile=True)
    page = mobile.new_page()
    page.goto(f"{base}/result/{token}")
    for width in (390, 360):
        page.set_viewport_size({"width": width, "height": 800})
        check(f"ux4-2: the CSV links are 44 px tall and nothing overflows at {width} px", page.evaluate("""() => {
            const links = [...document.querySelectorAll('a[href$=".csv"]')];
            const root = document.documentElement;
            return links.length === 2 && links.every(e => e.getBoundingClientRect().height >= 44) && root.scrollWidth === root.clientWidth;
        }"""))
    mobile.close()


def brand_checks(ctx, base: str) -> None:
    """UX-5-3: every screen shows the brand; on /result a sticky bar keeps "Analizar otro PDF" reachable."""
    doc = pymupdf.open()
    for i in range(4):
        doc.new_page().insert_text((72, 72), f"Mail: ana{i}@example.com", fontsize=11)
    page = ctx.new_page()
    page.goto(base + "/")
    brand = page.locator("header a.brand")
    check("ux5-3: / shows the logo and the name", brand.inner_text().strip() == "AnonPDF" and brand.locator("svg").count() == 1)
    check("bar: the / heading says what the page does", page.locator("h1").inner_text().strip() == "Anonimizá tus PDFs")
    check("bar: / is on step 1", page.locator("header [aria-current=step]").all_inner_texts() == ["1. Subir"])
    check("bar: / has no link to analyze another PDF", page.locator("header a.again").count() == 0)
    for width in (320, 390, 1280):
        page.set_viewport_size({"width": width, "height": 700})
        check(f"bar: the / header fits and the page starts at the top at {width} px", page.evaluate("""() => {
            const h = document.querySelector('header'), root = document.documentElement;
            return !!h && h.scrollWidth <= h.clientWidth && root.scrollWidth <= root.clientWidth
                && h.getBoundingClientRect().top === 0 && !!h.querySelector('.lang').getClientRects().length
                && document.querySelector('h1').getBoundingClientRect().top >= h.getBoundingClientRect().bottom; }"""))
    page.set_viewport_size({"width": 1280, "height": 700})
    bar_height = "() => document.querySelector('header')?.offsetHeight"
    index_height = page.evaluate(bar_height)
    check("ux5-3: / has a tab icon", page.locator("link[rel=icon]").count() == 1)
    page.close()

    page = open_preview(ctx, base, doc.tobytes())
    token = page.url.rsplit("/", 1)[1]
    check("bar: / and /preview have the same header height", index_height is not None and page.evaluate(bar_height) == index_height)
    brand = page.locator("header a.brand")
    check("ux5-3: /preview shows the brand, linked to the start", brand.count() == 1 and brand.get_attribute("href") == "/" and brand.inner_text().strip() == "AnonPDF")
    check("ux5-3: /preview has a tab icon", page.locator("link[rel=icon]").count() == 1)
    for width in (390, 360):
        page.set_viewport_size({"width": width, "height": 800})
        check(f"ux5-3: the /preview header fits its content at {width} px", page.evaluate("""() => {
            const h = document.querySelector('header'), root = document.documentElement;
            return h.scrollHeight <= h.clientHeight && h.scrollWidth <= h.clientWidth && root.scrollWidth === root.clientWidth
                && document.querySelector('header h1').getClientRects().length === 1
                && document.querySelector('header h1').offsetHeight < 30; }"""))
    # Leaving through the brand must not lose the review: Back brings the decisions home.
    page.set_viewport_size({"width": 1280, "height": 900})
    page.locator("li[data-id] input:visible").first.uncheck()
    if brand.count():
        brand.click()
        page.wait_for_url(base + "/")
        page.goto(f"{base}/preview/{token}")
        check("ux5-3: leaving /preview through the brand keeps the review", not page.locator("li[data-id] input:visible").first.is_checked())

    ctx.request.post(f"{base}/redact/{token}", data={"disabled_ids": [], "manual": []})
    page.goto(f"{base}/result/{token}")
    check("bar: / and /result have the same header height", index_height is not None and page.evaluate(bar_height) == index_height)
    brand = page.locator("header a.brand")
    again = page.get_by_role("link", name="Analizar otro PDF", exact=True)
    check("ux5-3: /result shows the brand, linked to the start", brand.count() == 1 and brand.get_attribute("href") == "/" and brand.inner_text().strip() == "AnonPDF")
    check("ux5-3: /result has one link to analyze another PDF, in the header", again.count() == 1 and again.get_attribute("href") == "/" and again.evaluate("e => !!e.closest('header')"))
    check("ux5-3: /result has a tab icon", page.locator("link[rel=icon]").count() == 1)
    check("ux5-3: the step indicator is on step 3", page.locator("header [aria-current=step]").all_inner_texts() == ["3. Descargar"])
    check("ux5-3: the download is above the fold and before the removed data", page.evaluate("""() => {
        const b = document.querySelector('a.btn').getBoundingClientRect(), l = document.querySelector('ul.removed');
        return !!l && b.bottom <= innerHeight && b.bottom <= l.getBoundingClientRect().top; }"""))
    for width in (1280, 390, 360):
        page.set_viewport_size({"width": width, "height": 800})
        page.evaluate("scrollTo(0, document.body.scrollHeight)")
        check(f"ux5-3: at the end of /result the link is still on screen at {width} px", page.evaluate("""() => {
            const a = document.querySelector('header a.again'); if (!a || scrollY < 200) return false;
            const r = a.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight && r.right <= innerWidth && r.height >= 44
                && a.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)); }"""))
        check(f"ux5-3: /result does not overflow at {width} px", page.evaluate("document.documentElement.scrollWidth === document.documentElement.clientWidth"))
        check(f"ux5-3: the name AnonPDF is visible on /result at {width} px", page.locator("header").get_by_text("AnonPDF", exact=True).count() == 1 and page.locator("header").get_by_text("AnonPDF", exact=True).is_visible())
    page.close()


def apply_bar_checks(ctx, base: str) -> None:
    """ux6-3: the apply action stays on screen on desktop, and the fixed bar never hides the focused control on phones."""
    # Share of the focused element left visible between the sticky header and the fixed apply bar.
    stop_js = """() => { const e = document.activeElement; if (!e || e === document.body) return null;
        if (e.closest('header, .apply-box')) return { share: 1 };
        const r = e.getBoundingClientRect(), top = document.querySelector('header').getBoundingClientRect().bottom;
        const bottom = Math.min(innerHeight, document.querySelector('.apply-box').getBoundingClientRect().top);
        return { share: Math.max(0, Math.min(r.bottom, bottom) - Math.max(r.top, top)) / r.height,
                 name: `${e.tagName}#${e.id}.${e.className} ${e.getAttribute('aria-label') || e.textContent.trim()}` }; }"""
    # On desktop the bar only covers what scrolls inside the panel.
    panel_stop_js = """() => { const e = document.activeElement; if (!e?.closest('aside') || e.closest('.apply-box')) return null;
        const r = e.getBoundingClientRect(), p = document.querySelector('aside').getBoundingClientRect();
        const top = document.querySelector('.apply-box').getBoundingClientRect().bottom;
        return { share: Math.max(0, Math.min(r.bottom, p.bottom) - Math.max(r.top, top)) / r.height, name: e.id || e.className }; }"""

    def covered(page, key: str, js: str) -> tuple[int, list]:
        """Walk every keyboard stop; return how many were measured and the ones more than half covered."""
        page.evaluate("document.activeElement.blur()")
        seen, hidden = 0, []
        for _ in range(200):
            page.keyboard.press(key)
            if page.evaluate("document.activeElement === document.body"):
                break
            stop = page.evaluate(js)
            if stop:
                seen += 1
                if stop["share"] < 0.5:
                    hidden.append(stop)
        return seen, hidden

    docs = {"mixto": corpus_pdf("mixto.pdf"), "statement": layout_a().pdf}
    for name, pdf in docs.items():
        page = open_preview(ctx, base, pdf)
        page.set_viewport_size({"width": 1280, "height": 600})
        page.evaluate("document.querySelector('aside').scrollTo(0, 1e6)")
        check(f"ux6-3: the apply button is on screen with the {name} panel scrolled to the end", page.evaluate("""() => {
            const a = document.querySelector('aside'), b = document.getElementById('apply'), r = b.getBoundingClientRect(), p = a.getBoundingClientRect();
            return a.scrollTop > 100 && r.top >= p.top && r.bottom <= p.bottom
                && Math.abs(b.closest('.apply-box').getBoundingClientRect().top - p.top - a.clientTop) < 1 // no gap above it
                && document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === b; }"""))
        check(f"ux6-3: the apply bar is opaque and spans the {name} panel", page.evaluate("""() => {
            const a = document.querySelector('aside'), x = document.querySelector('.apply-box');
            return getComputedStyle(x).backgroundColor === getComputedStyle(a).backgroundColor && x.offsetWidth === a.clientWidth && a.scrollWidth === a.clientWidth; }"""))
        for key in ("Tab", "Shift+Tab"):
            seen, hidden = covered(page, key, panel_stop_js)
            check(f"ux6-3: {key} leaves no {name} panel control under the bar at 1280 px {hidden[:2]}", seen > 5 and not hidden)
        page.close()
        for width in (390, 360):
            touch = ctx.browser.new_context(locale="es-PY", viewport={"width": width, "height": 800}, has_touch=True, is_mobile=True)
            page = open_preview(touch, base, pdf)
            check(f"ux6-3: the {name} bar ends at the bottom edge at {width} px", page.evaluate("document.querySelector('.apply-box').getBoundingClientRect().bottom === innerHeight"))
            check(f"ux6-3: the title is not smaller than the section titles at {width} px ({name})", page.evaluate("""() => {
                const size = s => parseFloat(getComputedStyle(document.querySelector(s)).fontSize);
                const h = document.querySelector('header h1');
                return size('header h1') >= size('h2') && h.scrollWidth <= h.clientWidth; }"""))
            for key in ("Tab", "Shift+Tab"):
                seen, hidden = covered(page, key, stop_js)
                check(f"ux6-3: {key} leaves no {name} stop more than half covered at {width} px ({len(hidden)}) {hidden[:2]}", seen > 5 and not hidden)
            touch.close()


def wording_checks(ctx, base: str) -> None:
    """UX-r2-5: one verb ("eliminar") for the effect; "redacci*" never reaches the user."""
    def clean(name: str, page) -> None:
        text = perceivable_text(page).lower()
        check(f"ux-r2-5: no 'redacci'/'redact' in the perceivable text of {name}", "redacci" not in text and "redact" not in text)

    page = ctx.new_page()
    page.goto(base + "/")
    clean("/", page)
    page.close()

    page = open_preview(ctx, base)
    clean("/preview", page)
    check("ux-r2-5: the primary button names the effect", page.locator("#apply").inner_text() == "Eliminar los datos marcados")
    page.route("**/redact/**", lambda route: None)  # hold the request to read the busy state
    page.locator("#apply").click()
    check("ux-r2-5: the busy state of the preview says 'Eliminando'", page.locator("#apply").inner_text() == "Eliminando…" and announced(page, "Eliminando"))
    clean("/preview while applying", page)
    page.close()
    for status, body, expected, name in ((500, "{}", "No se pudieron", "the generic apply error"), (404, '{"detail": "x"}', "expiró", "the expired-session message")):
        page = open_preview(ctx, base)
        page.route("**/redact/**", lambda route, request, status=status, body=body: route.fulfill(status=status, content_type="application/json", body=body))
        page.locator("#apply").click()
        expect(page.locator("#applyError")).to_contain_text(expected)
        clean(f"/preview with {name}", page)
        page.close()

    page = open_preview(ctx, base)
    token = page.url.rsplit("/", 1)[1]
    ctx.request.post(f"{base}/redact/{token}", data={"disabled_ids": [], "manual": [{"page_num": 1, "x": 0.1, "y": 0.1, "width": 0.2, "height": 0.1}]})
    page.goto(f"{base}/result/{token}")
    clean("/result", page)
    check("ux-r2-5: the manual box keeps the word 'tachadura' on /result", "tachadura manual" in perceivable_text(page).lower())
    page.close()


def status_text(page, text: str) -> bool:
    try:
        expect(page.locator("[role=status]").filter(has_text=text)).to_have_count(1, timeout=2000)
        return True
    except Exception:
        return False


def async_state_checks(ctx, base: str) -> None:
    """UX-4: the upload error and both in-progress states reach a screen reader."""
    page = ctx.new_page()
    page.goto(base + "/?error=not_pdf")
    check("ux4: upload error is an alert", page.locator(".error").get_attribute("role") == "alert")
    # 204 keeps the browser on this document, so the in-progress state stays on screen while it is checked.
    page.route("**/upload", lambda route: route.fulfill(status=204))
    page.locator("#file").set_input_files({"name": "u.pdf", "mimeType": "application/pdf", "buffer": make_pdf()})
    check("ux4: no status is announced before submitting", not status_text(page, "Analizando"))
    page.locator("#submitBtn").click()
    check("ux4: upload progress is announced in a status region", status_text(page, "Analizando"))
    page.close()

    page = open_preview(ctx, base)
    page.route("**/redact/*", lambda route: route.fulfill(status=204))
    page.locator("#apply").click()
    check("ux4: apply progress is announced in a status region", status_text(page, "Eliminando"))
    check("ux4: no console or page errors", page.errors == [])
    page.close()


def english_checks(browser, base: str) -> None:
    """The whole flow in English for an English browser, and the switch keeps the review in progress."""
    spanish = re.compile(r"[áéíóúñ¿¡«]|\b(?:de|la|los|las|para|página|datos|eliminar|una?|con|que|se)\b", re.I)

    def clean(name: str, page) -> None:
        left = [line for line in perceivable_text(page).splitlines() if spanish.search(line.replace("Español", ""))]
        check(f"i18n: no Spanish is left on {name} {left[:3]}", not left)

    for width in (1280, 390, 360, 320):
        ctx = browser.new_context(locale="en-US", viewport={"width": width, "height": 800})
        page = ctx.new_page()
        page.goto(base + "/")
        page.locator("details.help > summary").click()
        fits = "document.documentElement.scrollWidth === document.documentElement.clientWidth"
        check(f"i18n: / fits at {width} px in English", page.evaluate(fits))
        if width == 1280:
            check("i18n: the page declares English", page.locator("html").get_attribute("lang") == "en")
            clean("/", page)
        page.close()

        if width == 1280:
            page = open_preview(ctx, base, corpus_pdf("us_document.pdf"))  # an English document, so any Spanish is ours
            clean("/preview", page)
            page.locator("#manualMode").click()
            clean("/preview while drawing", page)
            page.close()

        page = open_preview(ctx, base, corpus_pdf("tabla_imagen.pdf"))
        check(f"i18n: /preview fits at {width} px in English", page.evaluate(fits))
        title = page.locator("header h1").evaluate("e => e.getClientRects().length === 1 && e.offsetHeight < 40")
        check(f"i18n: the /preview title keeps one line at {width} px", title)
        token = page.url.rsplit("/", 1)[1]
        if width == 1280:
            check("i18n: the apply button is in English", page.locator("#apply").inner_text() == "Remove the marked data")
            summary = page.locator("#applySummary").inner_text()
            check("i18n: the summary is in English", re.fullmatch(r"\d+ items will be removed\.", summary) is not None)
            box = page.locator("#findingsList li[data-id] input").first
            box.uncheck()
            check("i18n: a change is announced in English", announced(page, "will be kept"))
            before = page.locator("#selCount").inner_text()
            check("i18n: the counter is in English", re.fullmatch(r"\d+ of \d+ marked", before) is not None)
            page.locator("#manualMode").click()
            check("i18n: drawing mode is announced in English", announced(page, "Drawing mode on"))
            page.locator("#manualMode").click()
            page.locator("header .lang").click()
            expect(page.locator("#apply")).to_have_text("Eliminar los datos marcados")
            check("i18n: switching keeps the review in progress", page.locator("#selCount").inner_text() == before.replace("of", "de").replace("marked", "marcados"))
            page.locator("header .lang").click()
            expect(page.locator("#apply")).to_have_text("Remove the marked data")
        page.locator("#apply").click()
        page.wait_for_url("**/result/*")
        check(f"i18n: /result fits at {width} px in English", page.evaluate(fits))
        if width == 1280:
            clean("/result", page)
        check(f"i18n: no console or page errors at {width} px", page.errors == [])
        ctx.close()


def csp_checks(ctx, base: str) -> None:
    """The real CSP must be active in this run: header present and eval actually blocked."""
    page = open_preview(ctx, base)
    resp = page.goto(page.url)
    csp = resp.headers.get("content-security-policy", "")
    check("csp: header is sent on the preview page", "default-src 'self'" in csp and "'unsafe-eval'" not in csp)
    # Code Playwright itself evaluates is exempt from eval blocking, so provoke the page's own eval path (string timer)
    # and wait for the browser to report the violation.
    violation = page.evaluate("""() => new Promise(resolve => {
        document.addEventListener('securitypolicyviolation', e => resolve(e.effectiveDirective + ':' + e.blockedURI), { once: true });
        setTimeout('window.__evaluated = true', 0);
        setTimeout(() => resolve('none'), 2000);
    })""")
    check("csp: string eval is blocked in the page", violation == "script-src:eval" and page.evaluate("() => window.__evaluated") is None)
    page.close()


def main() -> None:
    box_constants = template_constants()
    proc, base = start_server()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            ctx = browser.new_context(locale="es-PY", viewport={"width": 1280, "height": 900})
            finding_checks(ctx, base)
            keyboard_box_checks(ctx, base, box_constants)
            mobile_checks(ctx, base)
            touch_target_checks(ctx, base)
            step_indicator_checks(ctx, base)
            mobile_panel_checks(ctx, base)
            round_trip_checks(ctx, base)
            restore_checks(ctx, base)
            result_checks(ctx, base)
            retention_checks(ctx, base)
            kept_findings_checks(ctx, base)
            statement_result_checks(ctx, base)
            brand_checks(ctx, base)
            apply_bar_checks(ctx, base)
            wording_checks(ctx, base)
            type_group_checks(ctx, base)
            undo_checks(ctx, base)
            roving_checks(ctx, base)
            csp_checks(ctx, base)
            index_checks(ctx, base)
            index_help_checks(ctx, base)
            palette_checks(ctx, base)
            page_image_checks(ctx, base)
            help_text_checks(ctx, base)
            async_state_checks(ctx, base)
            english_checks(browser, base)
            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
    if failures:
        print(f"\nFAILED: {len(failures)}")
        sys.exit(1)
    print("\nALL PASS")


if __name__ == "__main__":
    main()
