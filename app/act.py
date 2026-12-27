"""Runs when a button on an Orbitary notification is pressed (Windows opens an orbitary: link with this, no window).
It just tells the running app which button it was; the app checks the secret in the link before doing anything."""
import json
import os
import sys
import urllib.request


def _port():
    """This copy's port: private\\app.json can change it (see app/config.py)."""
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "private", "app.json"), encoding="utf-8") as f:
            return int(json.load(f).get("port") or 8195)
    except (OSError, ValueError, TypeError):
        return 8195


def main():
    if len(sys.argv) < 2 or not sys.argv[1].lower().startswith("orbitary:"):
        return
    body = json.dumps({"link": sys.argv[1]}).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{_port()}/api/toast", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=60).read()
    except Exception:
        pass


if __name__ == "__main__":
    main()
