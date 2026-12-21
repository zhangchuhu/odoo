"""Run the candidate unpacked Chrome extension on an intercepted five-viewport search."""

import hashlib
import subprocess
import html
import json
from pathlib import Path
import sqlite3
import tempfile
from time import monotonic
from urllib.parse import quote

from playwright.sync_api import sync_playwright

from .term_496 import check_recovery, source, worker


def markup(terms, batches):
    screens = []
    for batch in batches:
        cards = []
        for c in batch["observation"]["observations"]:
            sales = html.escape(c["sales_text"] or "")
            badge = (
                f'<span class="bs-product-card__sales-label">{sales}</span>'
                if sales
                else ""
            )
            cards.append(
                f'<article class="bs-product-card product-list__item"><a href="{html.escape(c["url"])}"><img width="36" height="36" src="{html.escape(c["thumbnail_url"])}"><h3>{html.escape(c["title"][:45])}</h3></a>{badge}</article>'
            )
        screens.append("".join(cards))
    return """<style>body{height:800vh}main{position:fixed;inset:0;background:white}.product-list{display:grid;grid-template-columns:repeat(4,1fr)}article{height:120px}h3{margin:2px}</style>
    <main><input type=search value="%s"><section class=product-list-v2__section><div class=product-list></div></section></main>
    <script>const screens=%s;function draw(){document.querySelector('.product-list').innerHTML=screens[Math.round(scrollY/(innerHeight-Math.floor(innerHeight*.2)))]||''}draw();onscroll=draw;</script>""" % (
        html.escape(terms[0], quote=True),
        json.dumps(screens),
    )


def popup_action(ctx, extension_id, tab, action):
    url = f"chrome-extension://{extension_id}/popup_entry.html"
    with ctx.expect_page() as opened:
        ctx.new_cdp_session(tab).send(
            "Target.createTarget", {"url": url, "background": True}
        )
    popup = opened.value
    try:
        popup.locator("#" + action + "Term").evaluate("button => button.click()")
        deadline = monotonic() + 10
        while monotonic() < deadline:
            status = json.loads(popup.locator("p").inner_text() or "{}")
            if status.get("error"):
                raise AssertionError(status)
            expected = {
                "start": "running",
                "finishSaved": "exported",
                "ack": "acknowledged",
            }
            if status.get(expected[action]):
                return status
            tab.wait_for_timeout(50)
        raise AssertionError("No popup action receipt")
    finally:
        popup.close()


def stored(bg, store, key):
    return bg.evaluate(
        """async ([name,key]) => {
        const db = await new Promise((resolve,reject) => {
            const req = indexedDB.open('shein-search-term-v1');
            req.onsuccess = () => resolve(req.result);
            req.onerror = () => reject(req.error);
        });
        try {
            return await new Promise((resolve,reject) => {
                const req=db.transaction(name).objectStore(name).get(key);
                req.onsuccess=()=>resolve(req.result ?? null);
                req.onerror=()=>reject(req.error);
            });
        } finally {db.close()}
    }""",
        [store, key],
    )


def main():
    terms, batches = source()
    with sqlite3.connect(":memory:") as db:
        step = worker(db, terms)
    term_id = step["term_id"]
    url = (
        "https://us.shein.com/pdsearch/"
        + quote(terms[0], safe="")
        + "/"
        + step["fragment"]
    )
    ext = Path(__file__).resolve().parents[2] / "shein_extension"
    with tempfile.TemporaryDirectory() as directory, sync_playwright() as pw:
        default = Path(directory) / "Default"
        default.mkdir()
        extension_id = (
            hashlib.sha256(str(ext).encode())
            .hexdigest()[:32]
            .translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
        )
        prefs = {
            "extensions": {"pinned_extensions": [extension_id]},
            "download": {"default_directory": directory},
        }
        (default / "Preferences").write_text(json.dumps(prefs))
        helper = Path(directory) / "press_toolbar"
        subprocess.run(
            [
                "swiftc",
                str(Path(__file__).with_name("press_toolbar.swift")),
                "-o",
                str(helper),
            ],
            check=True,
        )

        def launch():
            ctx = pw.chromium.launch_persistent_context(
                directory,
                channel="chromium",
                headless=False,
                args=[f"--disable-extensions-except={ext}", f"--load-extension={ext}"],
                downloads_path=directory,
            )

            def route(r):
                if "wrong-p-" in r.request.url:
                    r.fulfill(
                        content_type="text/html",
                        body="<h1>Wrong product 999999999</h1>",
                    )
                elif r.request.resource_type == "document":
                    r.fulfill(content_type="text/html", body=markup(terms, batches))
                else:
                    r.fulfill(
                        content_type="image/svg+xml",
                        body='<svg xmlns="http://www.w3.org/2000/svg" width="36" height="36"><rect width="36" height="36" fill="blue"/></svg>',
                    )

            ctx.route("https://**/*", route)
            tab = ctx.pages[0]
            tab.goto(url)
            tab.wait_for_selector("article")
            client = ctx.new_cdp_session(tab)
            client.send("Browser.setDownloadBehavior", {"behavior": "default"})
            return ctx, tab

        ctx, tab = launch()
        browser_session = ctx.browser.new_browser_cdp_session()
        processes = browser_session.send("SystemInfo.getProcessInfo")["processInfo"]
        (pid,) = [row["id"] for row in processes if row["type"] == "browser"]
        subprocess.run([str(helper), str(pid)], check=True)
        tab.bring_to_front()
        assert popup_action(ctx, extension_id, tab, "start")["running"]
        bg = ctx.service_workers[0]
        databases = {n: Path(directory) / f"worker-{n}.sqlite" for n in (0, 4)}
        for database in databases.values():
            with sqlite3.connect(database) as db:
                assert worker(db, terms)["term_id"] == term_id
        preconfirmed = False
        deadline = monotonic() + 25
        while monotonic() < deadline:
            state = stored(bg, "terms", term_id)
            if state and state["count"] >= 4 and not preconfirmed:
                rows = [stored(bg, "batches", [term_id, i])["batch"] for i in range(4)]
                with sqlite3.connect(databases[4]) as db:
                    receipt = worker(
                        db,
                        terms,
                        dict(
                            term_id=term_id,
                            first_batch=0,
                            batches=rows,
                            reason="more",
                            final_count=4,
                        ),
                    )
                    assert receipt["receipt"]["confirmed"] == 4
                preconfirmed = True
            if state and state["count"] == 5:
                break
            tab.wait_for_timeout(30)
        assert state["count"] == 5 and not state.get("exported"), state
        wrong = ctx.new_page()
        wrong.goto("https://us.shein.com/wrong-p-999999999.html")
        wrong.bring_to_front()
        deadline = monotonic() + 8
        while monotonic() < deadline:
            state = stored(bg, "terms", term_id)
            if state.get("paused"):
                break
            wrong.wait_for_timeout(50)
        assert state.get("paused") == "window_unavailable" and state["count"] == 5, (
            state
        )
        assert not bg.evaluate("async()=> (await chrome.downloads.search({})).length")
        ctx.close()

        ctx, tab = launch()
        assert popup_action(ctx, extension_id, tab, "finishSaved")["exported"]
        filename = Path(directory) / f"shein-term-{term_id}-0.json"
        deadline = monotonic() + 15
        while not filename.exists() and monotonic() < deadline:
            tab.wait_for_timeout(100)
        assert filename.exists(), [p.name for p in Path(directory).glob("*.json")]
        packet = json.loads(Path(filename).read_text())["data"]
        assert (
            packet["term_id"] == term_id
            and packet["reason"] == "read_failure"
            and packet["final_count"] == 5
        )
        for prefix in (0, 4):
            print(
                json.dumps(
                    check_recovery(terms, packet["batches"], prefix, databases[prefix])
                )
            )
        ack = f"#codex-term-ack={term_id}~5~{quote(terms[0], safe='')}"
        tab.goto(url.split("#")[0] + ack)
        assert popup_action(ctx, extension_id, tab, "ack")["acknowledged"]
        ctx.close()


if __name__ == "__main__":
    main()
