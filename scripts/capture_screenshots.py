"""Capture authentic screenshots of the running dashboard (development tool).

Usage (dashboard already running on 127.0.0.1:8501, Chrome or Chromium installed):

    uv run python scripts/capture_screenshots.py --chrome PATH_TO_CHROME_EXE

It starts a headless Chrome with a throw-away profile, opens the dashboard, clicks each
page in the sidebar, waits for Streamlit to finish rendering, and saves one PNG per page
in docs/screenshots/. Nothing is retouched: what is saved is what the browser rendered.
Only localhost is contacted.
"""

import argparse
import base64
import json
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from websockets.sync.client import connect

PAGES = ("Overview", "Projects", "Import history", "Exceptions", "Reports", "Ask Aurum")
DEBUG_PORT = 9333


class Browser:
    def __init__(self, ws_url: str) -> None:
        self.ws = connect(ws_url, max_size=50_000_000)  # closed when the process ends
        self.next_id = 0

    def call(self, method: str, **params) -> dict:
        self.next_id += 1
        self.ws.send(json.dumps({"id": self.next_id, "method": method, "params": params}))
        while True:
            message = json.loads(self.ws.recv())
            if message.get("id") == self.next_id:
                return message.get("result", {})

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        return result.get("result", {}).get("value")

    def wait_idle(self, timeout: float = 30) -> None:
        """Wait until Streamlit shows no 'running' indicator for a moment."""
        deadline, quiet = time.time() + timeout, 0
        while time.time() < deadline and quiet < 3:
            running = self.evaluate(
                "!!document.querySelector('[data-testid=\"stStatusWidget\"]') || "
                "document.querySelectorAll('[data-testid=\"stSkeleton\"]').length > 0"
            )
            quiet = 0 if running else quiet + 1
            time.sleep(0.7)

    def click_text(self, text: str) -> bool:
        script = f"""
        (() => {{
          const wanted = {json.dumps(text)};
          const sidebar = document.querySelector('[data-testid="stSidebar"]') || document;
          const nodes = [...sidebar.querySelectorAll('label, a, button, p, span')];
          const hit = nodes.find(n => n.innerText && n.innerText.trim() === wanted);
          if (!hit) return false;
          (hit.closest('label, a, button') || hit).click();
          return true;
        }})()"""
        return bool(self.evaluate(script))

    def screenshot(self, path: Path) -> None:
        """Capture the viewport as rendered (the window is created tall enough)."""
        data = self.call("Page.captureScreenshot", format="png")
        path.write_bytes(base64.b64decode(data["data"]))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chrome", required=True)
    parser.add_argument("--url", default="http://127.0.0.1:8501")
    parser.add_argument("--out", type=Path, default=Path("docs/screenshots"))
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=2000)
    args = parser.parse_args()
    if not args.url.startswith(("http://127.0.0.1", "http://localhost")):
        parser.error("only a local dashboard can be captured")
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aurum-chrome-") as profile:
        chrome = subprocess.Popen(  # noqa: S603 - fixed arguments, local browser
            [
                args.chrome,
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--no-first-run",
                f"--user-data-dir={profile}",
                f"--remote-debugging-port={DEBUG_PORT}",
                "--remote-allow-origins=*",
                f"--window-size={args.width},{args.height}",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            return capture(args)
        finally:
            chrome.terminate()
            chrome.wait(timeout=10)


def capture(args) -> int:
    targets = []
    for _ in range(40):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json") as r:  # noqa: S310
                targets = [t for t in json.loads(r.read()) if t.get("type") == "page"]
            if targets:
                break
        except OSError:
            time.sleep(0.5)
    browser = Browser(targets[0]["webSocketDebuggerUrl"])
    browser.call("Page.enable")
    browser.call("Page.navigate", url=args.url)
    time.sleep(4)
    browser.wait_idle()
    missing = []
    for number, page in enumerate(PAGES, start=1):
        if number > 1 and not browser.click_text(page):
            missing.append(page)
            continue
        time.sleep(1.5)
        browser.wait_idle()
        name = f"{number:02d}-{page.lower().replace(' ', '-')}.png"
        browser.screenshot(args.out / name)
        print(f"saved {args.out / name}")
    if missing:
        print(f"pages not found in the sidebar: {', '.join(missing)}")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
