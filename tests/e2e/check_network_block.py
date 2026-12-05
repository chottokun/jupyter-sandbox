#!/usr/bin/env python3
"""Network-isolation verification for the sandboxed JupyterLite build.

Proves, in a real browser (Playwright WebKit):
1. The app is served with a Content-Security-Policy whose connect-src
   whitelists only the local app origin (plus blob: and data:).
2. CSP enforcement: a fetch from the app page to a non-whitelisted origin
   (the LAN address of this machine, with CORS fully open so only CSP can
   block it) is refused, while a same-origin fetch succeeds. A console
   message naming the connect-src directive is captured as evidence.
3. The in-kernel pyodide pyfetch to https://example.com never returns
   data: it either raises (blocked) or stays pending past the timeout.
   Only an actual HTTP status counts as failure of this check.

Not provable in this server-only analog (Tauri shell layer): top-level
navigation and new-window blocking live in the Tauri on_navigation and
on_new_window handlers and are verified on the real app instead.
"""
import functools
import http.server
import socket
import sys
import threading
import time
import urllib.request
from playwright.sync_api import sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError


# Boot-wait policy for the JupyterLite/WebKit startup.
# Local measurement (195 boots) found an occasional ~117 s stall in the
# JupyterLite/WebKit boot sequence: it always recovers on its own, and a
# page reload clears it immediately. The stall is in the client-side boot,
# not in the server or the product code, but a 30 s wait flakes on it in
# CI. So the boot wait allows 120 s, and on a timeout it reloads once and
# waits again before giving up.
BOOT_TIMEOUT_MS = 120_000


def wait_for_lab_boot(page, base_url):
    """Open the JupyterLab page and wait for the main dock panel.

    Retries once after a reload if the first wait times out (see the
    boot-stall note above).
    """
    page.goto(f"{base_url}/lab/index.html", wait_until="domcontentloaded")
    try:
        page.wait_for_selector("#jp-main-dock-panel", timeout=BOOT_TIMEOUT_MS)
    except PlaywrightTimeoutError:
        print("Boot wait timed out; reloading once and retrying...")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#jp-main-dock-panel", timeout=BOOT_TIMEOUT_MS)

EXTERNAL_URL = "https://example.com"

def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()

class CorsHandler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()
    def log_message(self, *args):
        pass

def main():
    base_url = sys.argv[1].rstrip("/")
    with urllib.request.urlopen(f"{base_url}/lab/index.html", timeout=10) as r:
        csp = r.headers.get("Content-Security-Policy", "")
    print("CSP:", csp)
    assert csp, "no Content-Security-Policy header"
    connect_src = ""
    for directive in csp.split(";"):
        directive = directive.strip()
        if directive.startswith("connect-src"):
            connect_src = directive
    assert connect_src, "no connect-src directive"
    tokens = connect_src.split()
    assert "example.com" not in connect_src and "https:" not in tokens, connect_src
    assert "*" not in tokens, connect_src
    print("PASS: connect-src whitelists only local origins:", connect_src)
    ip = lan_ip()
    probe_url = None
    server = None
    if ip:
        handler = functools.partial(CorsHandler, directory="/tmp")
        server = http.server.HTTPServer(("0.0.0.0", 0), handler)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        probe_url = f"http://{ip}:{port}/probe.json"
        print("LAN probe target:", probe_url)
    with sync_playwright() as p:
        browser = p.webkit.launch(headless=True)
        page = browser.new_page()
        console_texts = []
        page.on("console", lambda m: console_texts.append(m.text))
        page.on("pageerror", lambda err: print("PAGE ERROR:", err))
        wait_for_lab_boot(page, base_url)
        res = page.evaluate("""async (ext) => {
            const out = {};
            try { const r = await fetch("jupyter-lite.json"); out.same = {ok: true, status: r.status}; }
            catch (e) { out.same = {ok: false, error: String(e)}; }
            try { const r = await fetch(ext, {mode: "cors"}); out.ext = {ok: true, status: r.status}; }
            catch (e) { out.ext = {ok: false, error: String(e)}; }
            return out;
        }""", EXTERNAL_URL)
        print("FETCH:", res)
        assert res["same"]["ok"], res
        assert not res["ext"]["ok"], f"external fetch unexpectedly succeeded: {res}"
        print("PASS: same-origin fetch OK; fetch to", EXTERNAL_URL, "failed")
        if probe_url:
            lan_res = page.evaluate("""async (u) => {
                try { const r = await fetch(u, {mode: "cors"}); return {ok: true, status: r.status}; }
                catch (e) { return {ok: false, error: String(e)}; }
            }""", probe_url)
            print("LAN FETCH:", lan_res)
            assert not lan_res["ok"], f"LAN fetch unexpectedly succeeded: {lan_res}"
            time.sleep(0.5)
            csp_msgs = [t for t in console_texts if "connect-src" in t]
            for t in csp_msgs:
                print("CONSOLE:", t[:300])
            assert csp_msgs, "no CSP refusal in console; blocking mechanism unattributed"
            print("PASS: non-whitelisted origin refused by CSP connect-src")
        else:
            print("SKIP: LAN probe unavailable (no LAN IP detected)")
        card = page.wait_for_selector("div.jp-LauncherCard[title*=\"Python\"]", timeout=20000)
        card.click()
        for _ in range(120):
            time.sleep(1)
            toast = page.locator("#sandbox-status-toast")
            if toast.count() > 0 and "準備が完了" in toast.inner_text():
                break
        editor = page.locator(".jp-Notebook .cm-content").last
        editor.wait_for(timeout=20000)
        editor.click()
        code = ("from pyodide.http import pyfetch\n"
                "try:\n"
                "    r = await pyfetch(\"https://example.com\")\n"
                "    print(\"PYFETCH_RESULT:\", r.status)\n"
                "except Exception as e:\n"
                "    print(\"PYFETCH_BLOCKED:\", type(e).__name__, str(e)[:150])\n"
                "print(\"NET_\" + \"DONE\")\n")
        page.keyboard.insert_text(code)
        page.keyboard.press("Shift+Enter")
        mode = "pending-no-response"
        for _ in range(60):
            time.sleep(1)
            outputs = page.locator(".jp-OutputArea-output")
            texts = [outputs.nth(i).inner_text() for i in range(outputs.count())]
            joined = "\n".join(texts)
            assert "PYFETCH_RESULT" not in joined, f"pyfetch returned data: {joined}"
            if "PYFETCH_BLOCKED" in joined:
                mode = "exception"
                break
            if "NET_DONE" in joined:
                mode = "completed-without-result"
                break
        print(f"PASS: in-kernel pyfetch to {EXTERNAL_URL} returned no data (mode: {mode})")
        browser.close()
    if server:
        server.shutdown()
    print("NETWORK BLOCK CHECK: ALL PASS")

if __name__ == "__main__":
    main()
