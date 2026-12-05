#!/usr/bin/env python3
"""Fix 2 verification: matplotlib Japanese font must be registered automatically
by the preload extension (no japanize import in user code)."""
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

CELL_CODE = (
    "import matplotlib\n"
    "import matplotlib.pyplot as plt\n"
    "from matplotlib import font_manager\n"
    "print(\"FAMILY:\", matplotlib.rcParams[\"font.family\"])\n"
    "print(\"UNICODE_MINUS:\", matplotlib.rcParams[\"axes.unicode_minus\"])\n"
    "print(\"FINDFONT:\", font_manager.findfont(font_manager.FontProperties(family=matplotlib.rcParams[\"font.family\"])))\n"
    "plt.plot([-1, 0, 1], [-1, 0, 1])\n"
    "plt.title(\"日本語タイトル\")\n"
    "plt.xlabel(\"横軸\")\n"
    "plt.ylabel(\"縦軸\")\n"
    "plt.show()\n"
    "print(\"FONT_CHECK_\" + \"DONE\")\n"
)

def main():
    if len(sys.argv) < 2:
        print("Usage: check_font_auto.py <base_url>")
        sys.exit(1)
    base_url = sys.argv[1].rstrip("/")
    t0 = time.time()
    with sync_playwright() as p:
        browser = p.webkit.launch(headless=True)
        page = browser.new_page()
        page.on("console", lambda msg: print("PAGE LOG:", msg.type, msg.text))
        page.on("pageerror", lambda err: print("PAGE ERROR:", err))
        wait_for_lab_boot(page, base_url)
        card = page.wait_for_selector("div.jp-LauncherCard[title*=\"Python\"]", timeout=20000)
        card.click()
        # Wait for the preload extension to finish (toast) before running the cell
        toast_done = False
        for _ in range(120):
            time.sleep(1)
            toast = page.locator("#sandbox-status-toast")
            if toast.count() > 0 and "準備が完了" in toast.inner_text():
                toast_done = True
                break
        print(f"Preload toast done: {toast_done} after {time.time()-t0:.0f}s")
        editor = page.locator(".jp-Notebook .cm-content").first
        editor.wait_for(timeout=20000)
        editor.click()
        page.keyboard.insert_text(CELL_CODE)
        page.keyboard.press("Shift+Enter")
        nb = page.locator(".jp-Notebook").first
        done = False
        for _ in range(240):
            time.sleep(1)
            outputs = page.locator(".jp-OutputArea-output")
            texts = [outputs.nth(i).inner_text() for i in range(outputs.count())]
            if any("FONT_CHECK_DONE" in t for t in texts):
                done = True
                break
        elapsed = time.time() - t0
        out_text = "\n".join(texts) if done else nb.inner_text()
        assert done, f"FONT_CHECK_DONE not in outputs after {elapsed:.0f}s. Notebook text:\n{nb.inner_text()}"
        print(f"Kernel+preload+cell completed in {elapsed:.0f}s")
        assert "Noto Sans JP" in out_text, f"Effective font family is not Noto Sans JP. Outputs:\n{out_text}"
        print("PASS: effective font.family includes Noto Sans JP")
        assert "UNICODE_MINUS: False" in out_text, f"axes.unicode_minus is not False. Outputs:\n{out_text}"
        print("PASS: axes.unicode_minus is False")
        assert "NotoSansJP" in out_text, f"findfont did not resolve to the bundled Noto font. Outputs:\n{out_text}"
        print("PASS: findfont resolves to bundled NotoSansJP font file")
        assert "Glyph" not in out_text and "missing from font" not in out_text, f"Glyph-missing warnings present. Outputs:\n{out_text}"
        print("PASS: no Glyph-missing warnings in output")
        browser.close()
    print("FONT AUTO-REGISTRATION CHECK: ALL PASS")

if __name__ == "__main__":
    main()
