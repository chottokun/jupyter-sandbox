#!/usr/bin/env python3
"""Phase 0 verification: kernel-side per-cell stdout cap (layer 1).

A cell that prints ~30,000 lines (~2.6 MB) must complete quickly because the
preload extension caps stdout at 512 KiB per cell, a truncation notice must
appear in that cell's output, and the following marker cell must run normally
(the per-cell counter resets). Run against a server started with the CI recipe.
"""
import sys
import time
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

FLOOD_CODE = (
    "for i in range(30000):\n"
    "    print('x' * 80 + str(i))\n"
)
MARKER_CODE = "print('STRESS_MARKER_OK')\n"
TIME_LIMIT_SEC = 30.0


def main():
    if len(sys.argv) < 2:
        print("Usage: check_stdout_cap.py <base_url>")
        sys.exit(1)
    base_url = sys.argv[1].rstrip("/")

    with sync_playwright() as p:
        browser = p.webkit.launch(headless=True)
        page = browser.new_page()
        page.on("console", lambda msg: print("PAGE LOG:", msg.type, msg.text))
        page.on("pageerror", lambda err: print("PAGE ERROR:", err))

        wait_for_lab_boot(page, base_url)
        card = page.wait_for_selector('div.jp-LauncherCard[title*="Python"]', timeout=20000)
        card.click()

        # Wait for the preload extension to finish before running cells
        toast_done = False
        for _ in range(120):
            time.sleep(1)
            toast = page.locator("#sandbox-status-toast")
            if toast.count() > 0 and "準備が完了" in toast.inner_text():
                toast_done = True
                break
        print(f"Preload toast done: {toast_done}")
        assert toast_done, "Preload did not finish within 120s"

        editor = page.locator(".jp-Notebook .cm-content").first
        editor.wait_for(timeout=20000)
        editor.click()

        t0 = time.time()
        page.keyboard.insert_text(FLOOD_CODE)
        page.keyboard.press("Shift+Enter")

        # Focus moves to the next cell; run the marker cell there
        time.sleep(1)
        page.keyboard.insert_text(MARKER_CODE)
        page.keyboard.press("Shift+Enter")

        marker_seen = False
        flood_text = ""
        elapsed = None
        for _ in range(70):
            time.sleep(0.5)
            outputs = page.locator(".jp-OutputArea-output")
            texts = [outputs.nth(i).inner_text() for i in range(outputs.count())]
            if texts:
                flood_text = texts[0]
            if any("STRESS_MARKER_OK" in t for t in texts):
                marker_seen = True
                elapsed = time.time() - t0
                break

        assert marker_seen, (
            "Marker cell did not complete. Outputs so far:\n"
            + "\n---\n".join(texts if 'texts' in dir() else [])
        )
        print(f"Flood + marker completed in {elapsed:.1f}s (limit {TIME_LIMIT_SEC}s)")
        assert elapsed <= TIME_LIMIT_SEC, f"Too slow: {elapsed:.1f}s > {TIME_LIMIT_SEC}s"

        assert "[truncated: per-cell stdout limit" in flood_text, (
            "Truncation notice not found in flood cell output. Head:\n"
            + flood_text[:500]
            + "\nTail:\n"
            + flood_text[-500:]
        )
        print("Truncation notice found in flood cell output")
        print(f"Flood cell rendered output length: {len(flood_text)} chars")
        assert len(flood_text) < 1_000_000, "Rendered output unexpectedly large"

        browser.close()

    print("PASS: stdout cap stress check")


if __name__ == "__main__":
    main()
