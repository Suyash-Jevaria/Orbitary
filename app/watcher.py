"""Autopilot, stage 1: the watcher. Runs while the app runs and Autopilot is on (off until the user turns it on).

- Every 5 s: which app/window is in front (Windows API, nearly free). Stretches are saved to the activity table.
- Reads the window in front with Windows' built-in OCR when it changes, and re-checks it every few seconds (setting,
  default 10). Saves only the lines that are new since earlier reads, to screen_notes. No screenshots are kept.
- Turns itself off while a game is in front (GAME_DIRS, or full screen in a program that isn't a known one) and back on
  after. Private windows are in the app log only as "(private)", without their title.
- Skips: while paused, while away (no mouse/keyboard for 5 min), while the PC is locked, and whenever a window from the
  skip list (password managers, banking, private/incognito browsing, sign-in pages...) is in front or on top of the
  window in front. Private windows beside or behind it don't matter: their pixels are never read.
Everything stays in data\\secretary.db on this PC. Later stages read these notes to spot plans, deadlines and tasks."""
import ctypes
import ctypes.wintypes as wt
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timedelta

from . import config, db

user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsIconic.argtypes = [wt.HWND]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULTS = {
    "on": False,
    "paused_until": None,
    "scan_minutes": 5,
    "scan_seconds": 10,
    "ignore_apps": ["claude.exe"],
    # pages Autopilot never reads: code/docs sites and test pages (their example text caused false pings)
    "ignore_titles": ["github", "gitlab", "readme", "localhost", "127.0.0.1", "stack overflow"],
    "popup_keep": False,
    # learning (learn.py): name activities, find routines / quiet popups during the day / evening recap / days of detail
    "learn": True, "speak": True, "recap": True, "keep_days": 90,
    "skip_apps": ["1password", "bitwarden", "keepass", "lastpass", "dashlane", "keeper", "enpass", "nordpass",
                  "protonpass", "authy", "authenticator"],
    "skip_words": ["inprivate", "incognito", "private browsing", "bank", "credit union", "paypal", "venmo", "zelle",
                   "chase", "wells fargo", "capital one", "robinhood", "coinbase", "password", "sign in", "log in",
                   "login", "2fa", "verification code"],
}
AWAY_AFTER = 300                                                            # seconds without input = away
STATE = {"status": "off", "detail": "", "last_scan": None, "last_scan_secs": None, "last_new_lines": 0,
         "skipped": "", "app": "", "title": "", "scans_today": 0, "day": None}
_scan_now = threading.Event()
_seen = deque(maxlen=4000)            # hashes of recent screen lines, so the same text isn't saved again
_seen_set = set()


# ---------------------------------------------------------------- settings
def settings():
    s = dict(DEFAULTS)
    s.update(config.settings().get("autopilot") or {})
    return s


def save(**changes):
    s = settings()
    s.update(changes)
    config.save_setting("autopilot", s)
    return s


def paused():
    p = settings().get("paused_until")
    if not p:
        return False
    try:
        return datetime.fromisoformat(p) > config.now()
    except ValueError:
        return False


def pause(minutes):
    """minutes=None: until tomorrow 8 AM. 0: resume."""
    if minutes == 0:
        return save(paused_until=None)
    now = config.now()
    until = (now + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0) if minutes is None \
        else now + timedelta(minutes=int(minutes))
    return save(paused_until=until.isoformat(timespec="seconds"))


# ---------------------------------------------------------------- what's on screen
def _title(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


PATHS = {}                            # program name -> where it is, for the user's one-click shortcuts (learn.py)


def _app(hwnd):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            name = os.path.basename(buf.value)
            PATHS[name.lower()] = buf.value
            return name
        return ""
    finally:
        kernel32.CloseHandle(h)


def foreground():
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", ""
    return _app(hwnd), _title(hwnd)


def _cloaked(hwnd):
    """Windows keeps some windows "visible" but never draws them (sleeping Store apps, other virtual desktops)."""
    v = wt.DWORD()
    return ctypes.windll.dwmapi.DwmGetWindowAttribute(wt.HWND(hwnd), 14, ctypes.byref(v), 4) == 0 and v.value != 0


def _overlap(a, b):
    """Do two (x, y, w, h) areas share any pixels?"""
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def windows_on_top():
    """[(app, title)] of windows drawn over the window in front (always-on-top ones), so their text would be read too."""
    from . import capture
    front = user32.GetForegroundWindow()
    area = capture.window_rect(front) if front else None
    if not area:
        return []
    out = []
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(hwnd, _):
        if hwnd == front:
            return False                                        # listed top to bottom: the rest are behind it
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd) and not _cloaked(hwnd):
            r = capture.window_rect(hwnd)
            if r and _overlap(r, area):
                out.append((_app(hwnd), _title(hwnd)))
        return True
    user32.EnumWindows(proc(cb), 0)
    return out


GAME_DIRS = re.compile(r"\\(steamapps\\common|epic games\\(?!launcher)|riot games|xboxgames|gog galaxy\\games|gog games"
                       r"|ea games|origin games|ubisoft game launcher\\games|battle\.net\\games|roblox|\.minecraft)\\", re.I)
NOT_GAMES = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "explorer.exe", "claude.exe", "code.exe",
             "powerpnt.exe", "winword.exe", "excel.exe", "acrobat.exe", "acrord32.exe", "vlc.exe", "zoom.exe", "teams.exe",
             "ms-teams.exe", "obs64.exe", "windowsterminal.exe", "mstsc.exe", "applicationframehost.exe", "photos.exe",
             "microsoft.photos.exe", "microsoft.media.player.exe", "spotify.exe", "discord.exe", "slack.exe", "notion.exe",
             "python.exe", "pythonw.exe", "secretary ai.exe", "lockapp.exe", "logonui.exe", "searchhost.exe",
             "shellexperiencehost.exe", "startmenuexperiencehost.exe", "snippingtool.exe", "devenv.exe", ""}


def gaming(app, title):
    """Is a video game in front? By where it's installed, or because an unknown program fills the whole screen."""
    a = app.lower()
    if GAME_DIRS.search(PATHS.get(a, "")) or a == "javaw.exe" and title.lower().startswith("minecraft"):
        return True
    if a in NOT_GAMES:
        return False
    from . import capture
    return capture.fullscreen()


def idle_seconds():
    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]
    li = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO))
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 0
    return (kernel32.GetTickCount() - li.dwTime) / 1000.0


# Everyday phrases that contain a skip word ("purchase" has "chase" in it). They're taken out of a title before the skip
# words are looked for, so "Chase - purchase history" is still private because of the other "chase".
HARMLESS = re.compile(r"purchas\w*|\b(question|test|word|item|food|blood|power|piggy|phrase|river|data) ?banks?\b"
                      r"|\b(design|blog|catalog|dialog)\b|\b(book|goal|house|time|score|shop|bee|gate)keep\w*", re.I)


def private_reason(windows, s=None):
    """Why the screen must not be read while these [(app, title), ...] are showing ('' if it's fine)."""
    s = s or settings()
    apps = [a.lower() for a in s["skip_apps"] if a.strip()]
    words = [w.lower() for w in s["skip_words"] if w.strip()]
    for app, title in windows:
        a, t = app.lower(), HARMLESS.sub(" ", title.lower())
        if a in ("lockapp.exe", "logonui.exe"):
            return "PC is locked"
        for x in apps:
            if x in a.replace(" ", "") or x in t.replace(" ", ""):
                return f"private app open ({x})"
        for w in words:
            if w in t:
                return f"private window open ({w})"
    return ""


# ---------------------------------------------------------------- activity log
_cur = {"app": None, "title": None, "id": None, "start": None, "saved": 0.0}


def _track(app, title, away):
    if away:
        app, title = "(away)", ""
    now = config.now()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    if (app, title) != (_cur["app"], _cur["title"]):
        _close_stretch()                                        # the last window's time, to the second
        rid = db.run("INSERT INTO activity(start, end, app, title, seconds) VALUES(?,?,?,?,0)",
                     (stamp, stamp, app, title[:300]))
        _cur.update(app=app, title=title, id=rid, start=now, saved=time.time())
    elif time.time() - _cur["saved"] > 30:
        db.run("UPDATE activity SET end=?, seconds=? WHERE id=?",
               (stamp, int((now - _cur["start"]).total_seconds()), _cur["id"]))
        _cur["saved"] = time.time()


def _close_stretch():
    if _cur["id"]:
        now = config.now()
        db.run("UPDATE activity SET end=?, seconds=? WHERE id=?",
               (now.strftime("%Y-%m-%d %H:%M:%S"), int((now - _cur["start"]).total_seconds()), _cur["id"]))
    _cur.update(app=None, title=None, id=None)


# ---------------------------------------------------------------- screen reading
def _python():
    from . import hotkeys
    return hotkeys._python()


def _norm(line):
    return re.sub(r"\s+", " ", line).strip()


OWN_TITLES = ("orbitary", config.NAME.lower(), "autopilot", "habits", "suggestions", "inbox", "image maker", "screen solve",
              "research desk", "researching")


def ignored(app, title, s=None):
    """Windows Autopilot never reads: Orbitary's own windows and apps on the ignore list (Claude by default)."""
    s = s or settings()
    a, t = (app or "").lower(), (title or "").lower().strip()
    if a in [x.lower() for x in s["ignore_apps"]]:
        return f"{app} is on the ignore list"
    if a in ("chrome.exe", "msedge.exe") and (t in OWN_TITLES or t.startswith(("orbitary", config.NAME.lower()))):
        return "that's Orbitary's own window"
    words = [w.lower() for w in s.get("ignore_titles", DEFAULTS["ignore_titles"]) if w.strip()]
    if any(w in t for w in words) or re.match(r"^[\w.-]+/[\w.-]+( at [\w./-]+)?( [-·:|] |$)", t):
        return "code and docs pages are on the ignore list"
    if a in ("pythonw.exe", "python.exe", "orbitary engine.exe", os.path.basename(config.LLAMA_EXE).lower(), "explorer.exe", "searchhost.exe", "shellexperiencehost.exe",
             "startmenuexperiencehost.exe", "lockapp.exe") or not t:
        return "nothing to read there"
    return ""


def scan(force=False):
    """Read the window in front once and save the new lines. force (Ctrl+Alt+W): check everything in it right away,
    even text it has seen before. Returns how many new lines were saved."""
    from . import capture
    t = time.time()
    app, title = foreground()
    rect = capture.window_rect()
    if not rect:
        return 0
    img = capture.grab_bmp(rect)
    if foreground() != (app, title):                 # they switched windows mid-read: don't file it under the wrong one
        return 0
    if private_reason(windows_on_top()):             # a private window popped up over it just now: drop the picture
        return 0
    text = capture.ocr(img)
    new = []
    for line in text.splitlines():
        line = _norm(line)
        if len(line) < 3:
            continue
        h = hashlib.sha1(line.lower().encode("utf-8")).hexdigest()[:16]
        if h in _seen_set:
            continue
        if len(_seen) == _seen.maxlen:
            _seen_set.discard(_seen[0])
        _seen.append(h)
        _seen_set.add(h)
        new.append(line)
    full = "\n".join(_norm(x) for x in text.splitlines() if len(_norm(x)) >= 3)
    if new:
        db.run("INSERT INTO screen_notes(ts, app, title, text) VALUES(?,?,?,?)",
               (config.now().strftime("%Y-%m-%d %H:%M:%S"), app, title[:300], "\n".join(new)[:8000]))
    if new or force:
        try:
            from . import spotter
            spotter.feed(full if force else "\n".join(new), app, title, full, force=force)
        except Exception as e:
            config.log("autopilot: spotter feed failed:", type(e).__name__, e)
    today = config.now().date().isoformat()
    if STATE["day"] != today:
        STATE.update(day=today, scans_today=0)
    STATE.update(last_scan=config.now().strftime("%I:%M %p").lstrip("0"), last_scan_secs=round(time.time() - t, 1),
                 last_new_lines=len(new), scans_today=STATE["scans_today"] + 1)
    return len(new)


def _prime():
    """Load recent lines so a restart doesn't save the same screen text again."""
    for r in db.q("SELECT text FROM screen_notes ORDER BY id DESC LIMIT 60")[::-1]:
        for line in r["text"].splitlines():
            h = hashlib.sha1(line.lower().encode("utf-8")).hexdigest()[:16]
            if h not in _seen_set:
                _seen.append(h)
                _seen_set.add(h)


def scan_now():
    _scan_now.set()


# ---------------------------------------------------------------- the loop
def status():
    s = settings()
    out = {k: STATE[k] for k in ("status", "detail", "last_scan", "last_scan_secs", "last_new_lines", "skipped",
                                 "app", "scans_today")}
    out.update(on=s["on"], paused_until=s["paused_until"] if paused() else None, scan_seconds=s["scan_seconds"],
               skip_apps=s["skip_apps"], skip_words=s["skip_words"], popup_keep=s["popup_keep"],
               ignore_titles=s["ignore_titles"], **{k: s[k] for k in ("learn", "speak", "recap", "keep_days")})
    return out


_read_now = threading.Event()


def read_now():
    """Ctrl+Alt+W: read the window in front right now and check it first, even when Autopilot is off or paused."""
    _read_now.set()
    _scan_now.set()


def _can_read(app, title, s):
    return private_reason([(app, title)] + windows_on_top(), s=s) or ignored(app, title, s)


def worker():
    _prime()
    last_scan, last_fp, changed_at, first_change = 0.0, None, 0.0, 0.0
    while True:
        try:
            s = settings()
            app, title = foreground()
            if _read_now.is_set():                      # the hotkey works whether Autopilot is on or not
                _read_now.clear()
                _scan_now.clear()
                from . import spotter
                why = _can_read(app, title, s)
                if why:
                    spotter.notify_plain("Can't read this window", why)
                else:
                    scan(force=True)
                last_scan = time.time()
            elif not s["on"] or paused():
                _close_stretch()
                _scan_now.clear()
                STATE.update(status="off" if not s["on"] else "paused", detail="", skipped="")
            else:
                if gaming(app, title):
                    _close_stretch()
                    _scan_now.clear()
                    last_fp = None
                    STATE.update(status="game", app="", title="", skipped="a game is open")
                    _scan_now.wait(2)
                    continue
                away = idle_seconds() > AWAY_AFTER
                own = private_reason([(app, title)], s=s)
                if own:                                 # the log only knows that something private was open
                    _track("(private)", "", away or own == "PC is locked")
                else:
                    _track(app, title, away)
                STATE.update(status="away" if away else "watching", app="" if own else app, title="" if own else title)
                from . import capture
                why = _can_read(app, title, s)
                if why:
                    STATE["skipped"] = f"not reading {app.replace('.exe', '')}: {why}"
                    last_fp = None
                elif not away:
                    STATE["skipped"] = ""
                    # Every half second: a tiny picture of the window. When it changes (a new message, another tab),
                    # read the text as soon as it stops changing (or at once if it keeps changing, e.g. a video).
                    rect = capture.window_rect()
                    fp = capture.fingerprint(rect) if rect else None
                    now = time.time()
                    if fp != last_fp:
                        if last_fp is None or not changed_at:
                            first_change = now
                        last_fp, changed_at = fp, now
                    settled = changed_at and (now - changed_at >= 0.4 or now - first_change >= 3)
                    due = now - last_scan >= max(3, float(s["scan_seconds"]))
                    if settled or due or _scan_now.is_set():
                        _scan_now.clear()
                        scan()
                        last_scan, changed_at = time.time(), 0.0
        except Exception as e:
            STATE.update(status="error", detail=f"{type(e).__name__}: {e}"[:200])
            config.log("autopilot watcher:", type(e).__name__, e)
            time.sleep(20)
        _scan_now.wait(0.4)


# ---------------------------------------------------------------- for the Autopilot page
def recent_notes(limit=30):
    return db.q("SELECT id, ts, app, title, text FROM screen_notes ORDER BY id DESC LIMIT ?", (limit,))


def activity_today():
    day = config.now().strftime("%Y-%m-%d")
    rows = db.q("SELECT app, SUM(seconds) AS secs FROM activity WHERE start >= ? AND app != '(away)' "
                "GROUP BY app ORDER BY secs DESC LIMIT 12", (day,))
    return [{"app": r["app"], "minutes": round((r["secs"] or 0) / 60)} for r in rows]


def counts():
    return {"notes": db.q("SELECT COUNT(*) AS n FROM screen_notes", one=True)["n"],
            "activity": db.q("SELECT COUNT(*) AS n FROM activity", one=True)["n"]}


def delete_note(nid):
    db.run("DELETE FROM screen_notes WHERE id=?", (int(nid),))


def forget():
    """After Delete history: start the current stretch fresh (the line memory is kept so old text isn't re-saved)."""
    _cur.update(app=None, title=None, id=None)
