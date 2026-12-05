#!/usr/bin/env python3
from pathlib import Path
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


def main():
    if len(sys.argv) < 3:
        print("Usage: python3 e2e_webkit.py <base_url> <data_dir>")
        sys.exit(1)

    base_url = sys.argv[1].rstrip("/")
    data_dir = Path(sys.argv[2])
    print(f"Connecting to JupyterLite server at {base_url} (data_dir={data_dir})...")

    with sync_playwright() as p:
        browser = p.webkit.launch(headless=True)
        page = browser.new_page()
        page.on("console", lambda msg: print("PAGE LOG:", msg.type, msg.text))
        page.on("pageerror", lambda err: print("PAGE ERROR:", err))

        wait_for_lab_boot(page, base_url)

        # 1. Verify injected jupyter-lite.json settings
        res = page.evaluate('fetch("/jupyter-lite.json").then(r => r.json())')
        kernel_settings = res["jupyter-config-data"]["settingsOverrides"][
            "@jupyterlite/pyodide-kernel-extension:kernel"
        ]
        assert "matplotlib" in kernel_settings["loadPyodideOptions"]["packages"]
        assert "pandas" in kernel_settings["loadPyodideOptions"]["packages"]
        assert "japanize-noto-sans-jp" in kernel_settings["piplitePreloadPackages"]
        assert "openpyxl" in kernel_settings["piplitePreloadPackages"]

        # 2. Open new Python notebook
        notebook_card = page.wait_for_selector(
            'div.jp-LauncherCard[title*="Python"]', timeout=20000
        )
        notebook_card.click()

        time.sleep(3)

        # 3. Type imports into cell without calling piplite.install
        cell_editor = page.locator(".jp-Notebook .cm-content").first
        cell_editor.wait_for(timeout=20000)
        cell_editor.click()

        test_code = (
            "import numpy as np\n"
            "import pandas as pd\n"
            "import matplotlib.pyplot as plt\n"
            "import japanize_noto_sans_jp\n"
            "import openpyxl\n"
            "with open('auto_synced_from_pyodide.txt', 'w', encoding='utf-8') as f:\n"
            "    f.write('SYNC_OK_123')\n"
            "print('E2E_PRELOAD_SUCCESS')\n"
        )

        page.keyboard.insert_text(test_code)
        page.keyboard.press("Shift+Enter")

        # 4. Wait for output area text (specifically in .jp-OutputArea-output)
        output_loc = page.locator(".jp-OutputArea-output").first
        success = False
        for _ in range(60):
            time.sleep(1)
            if (
                output_loc.count() > 0
                and "E2E_PRELOAD_SUCCESS" in output_loc.inner_text()
            ):
                success = True
                break

        assert success, (
            "Expected E2E_PRELOAD_SUCCESS in cell output. Got:\n"
            f"{page.locator('.jp-Notebook').first.inner_text()}"
        )
        print("SUCCESS: Preloaded packages imported without piplite.install!")

        # 5. Verify bidirectional file sync (Pyodide MEMFS -> Host Contents API)
        synced = False
        for _ in range(30):
            time.sleep(0.5)
            api_res = page.evaluate(
                'fetch("/api/contents/auto_synced_from_pyodide.txt").then(r => r.ok ? r.json() : null)'
            )
            if api_res and api_res.get("content") == "SYNC_OK_123":
                synced = True
                break

        assert synced, (
            "Expected auto_synced_from_pyodide.txt to be automatically synced to Host Contents API"
        )
        print("SUCCESS: Bidirectional file sync (MEMFS -> Host) verified!")

        # 6. Verify AI full notebook copy toolbar button exists
        toolbar_btn = page.locator(".ai-copy-notebook-btn").first
        assert toolbar_btn.is_visible(), "Expected AI notebook copy button in toolbar"
        print("SUCCESS: AI full notebook copy toolbar button verified!")

        browser.close()

    # 7. Disk proof (Stage C)
    disk_file = data_dir / "notebooks" / "auto_synced_from_pyodide.txt"
    assert disk_file.is_file(), f"Expected {disk_file} to exist on disk"
    disk_content = disk_file.read_text(encoding="utf-8")
    assert disk_content == "SYNC_OK_123", (
        f"Expected disk content 'SYNC_OK_123', got {disk_content!r}"
    )
    print("SUCCESS: Host-Drive disk persistence proof verified!")


if __name__ == "__main__":
    main()
