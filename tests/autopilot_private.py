"""Autopilot privacy checks with made-up window titles. The app code is copied to a temp folder first, so data\\ is never
opened. No Qwen4, no Telegram, nothing is read from the screen. One see-through window is opened for a second.
Run:  py -I -X utf8 tests\\autopilot_private.py"""
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
root = tempfile.mkdtemp(prefix="sec_ap_")
os.makedirs(os.path.join(root, "app"))
for f in ("__init__.py", "config.py", "db.py", "watcher.py", "capture.py"):
    shutil.copy(os.path.join(HERE, "app", f), os.path.join(root, "app"))
sys.path.insert(0, root)
from app import capture, watcher  # noqa: E402

bad = 0


def check(name, ok):
    global bad
    bad += not ok
    print(("PASS  " if ok else "FAIL  ") + name)


S = dict(watcher.DEFAULTS)
why = lambda title, app="chrome.exe": watcher.private_reason([(app, title)], S)
for t in ("Chase Online", "Chase - Purchase history", "JPMorganChase", "Bank of America", "Citibank", "Online Banking",
          "usbank.com", "Sign in - Google Accounts", "Design blog - InPrivate", "Blog incognito", "Login", "Keeper Vault",
          "Food bank - PayPal", "Design tool: sign in"):
    check(f"private: {t}", bool(why(t)))
for t in ("Purchase order 12", "Purchasing power", "Biology question bank", "Test bank ch. 4", "Food Bank volunteers",
          "Design inspiration", "Blog in progress", "Goalkeeper stats", "Bookkeeping 101", "Lab 4 report"):
    check(f"fine: {t}", not why(t))
check("private app with no title", bool(why("", "1Password.exe")))

# the read stops when a private window is on top, before or during the read
reads = []
watcher.foreground = lambda: ("chrome.exe", "Lab 4 report")
capture.grab_bmp = lambda rect: b""
capture.ocr = lambda img: reads.append(1) or ""
real_rect, real_top = capture.window_rect, watcher.windows_on_top
capture.window_rect = lambda hwnd=None: (0, 0, 800, 600)
watcher.windows_on_top = lambda: [("bitwarden.exe", "")]
check("worker check sees a private window on top", bool(watcher._can_read("chrome.exe", "Lab 4 report", S)))
watcher.scan()
check("picture dropped if one pops up mid-read", not reads)
watcher.windows_on_top = lambda: []
check("normal window is readable", not watcher._can_read("chrome.exe", "Lab 4 report", S))
watcher.scan()
check("normal window is read", len(reads) == 1)
capture.window_rect, watcher.windows_on_top = real_rect, real_top

check("overlap: touching sides don't count", not watcher._overlap((0, 0, 100, 100), (100, 0, 50, 50)))
check("overlap: partly covered counts", watcher._overlap((0, 0, 100, 100), (90, 90, 50, 50)))

# a real always-on-top window, fully see-through, over whatever is in front
import tkinter as tk  # noqa: E402
r = real_rect()
if r:
    top = tk.Tk()
    top.overrideredirect(True)
    top.title("Made-up Bank")
    top.attributes("-alpha", 0.0, "-topmost", True)
    top.geometry(f"200x120+{r[0] + r[2] // 2 - 100}+{r[1] + r[3] // 2 - 60}")
    front = watcher.user32.GetForegroundWindow()
    watcher.user32.GetForegroundWindow = lambda: front        # opening it may take the focus for a moment
    top.update()
    found = [t for _, t in watcher.windows_on_top()]
    check("real window on top is found", "Made-up Bank" in found)
    top.destroy()
    check("and gone once it closes", "Made-up Bank" not in [t for _, t in watcher.windows_on_top()])
else:
    print("SKIP  real window check: nothing is in front")
print("\nALL PASSED" if not bad else f"\n{bad} FAILED")
sys.exit(bool(bad))
