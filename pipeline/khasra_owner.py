#!/usr/bin/env python3
"""Print the owner name(s) of one Rajasthan khasra, using the public Bhu Naksha portal.

    pip install requests
    python khasra_owner.py

You pick each level from lists, then type the khasra (plot) number. At any list you can
type the number shown on the left, the portal code, or the exact Hindi name.

The portal calls are not a published API and can change without notice.
Request format taken from https://github.com/in-rolls/ror_raj_2026 (MIT).
"""

import re
import sys

import requests

BASE = "https://bhunaksha.rajasthan.gov.in/"
STATE = "08"
LEVELS = ("District", "Tehsil", "RI circle", "Halka", "Village", "Sheet")
TIMEOUT = 60

# Leave empty to be asked for every level. To fix a location, add its codes in order, e.g. ["27", "065"].
PRESET = []

OWNER_LINE = re.compile(r"^\s*\d+\.\)\s*(.*)$")
# The name ends where the relative, share, caste or address begins.
NAME_END = re.compile(
    r"\s(?:पुत्र|पुत्री|पत्नि|पत्नी|विधवा|पौत्र|पौत्री|माता|पिता)\s"
    r"|हिस्सा-|जाति-|\sसा\.|\sनिवासी\s|मकान संख्या-"
)

class LookupFailed(Exception):
    pass

def post(session, path, **form):
    try:
        r = session.post(BASE + path, data=form, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise LookupFailed(f"Could not reach the portal: {e}")
    if r.status_code not in (200, 204):
        raise LookupFailed(f"Portal returned HTTP {r.status_code}.")
    r.encoding = "utf-8"
    return r

def children(session, codes):
    """Return [(code, name), ...] for the level below the chosen codes."""
    r = post(
        session,
        "rest/Levels/ListsAfterLevel",
        state=STATE,
        level=len(codes),
        codes="".join(c + "," for c in codes),  # trailing comma is required
        hasmap="true",
    )
    try:
        entries = r.json()[0]
        items = {}
        for e in entries:
            code, name = str(e["code"]), str(e["value"])
            # A village can be listed twice (old and current): keep current.
            if code not in items or "चालु" in name:
                items[code] = name
    except (ValueError, LookupError, TypeError):
        raise LookupFailed("Portal sent an unexpected location list.")
    if not items:
        raise LookupFailed("Portal has no entries under this selection.")
    return list(items.items())


def choose(label, items):
    if label == "Sheet" and len(items) == 1:
        return items[0][0]
    print(f"\n{label}:")
    for i, (code, name) in enumerate(items, 1):
        print(f"  {i:>3}. {name}  [{code}]")
    value = input(f"{label}: ").strip()
    # Exact code first ("08", "002"), then list position, then name.
    for code, _ in items:
        if value == code:
            return code
    if value.isdecimal() and 1 <= int(value) <= len(items):
        return items[int(value) - 1][0]
    for code, name in items:
        if value == name.strip():
            return code
    raise LookupFailed(f"Invalid {label.lower()}: '{value}'")

def owner_names(info):
    """Pull only the names out of the portal's free-text owner block."""
    entries, current = [], None
    for line in info.split("\n"):
        line = line.strip()
        if not line:
            continue
        match = OWNER_LINE.match(line)
        if match:
            current = [match.group(1)]
            entries.append(current)
        elif line == "राज. सरकार":  # government land has no number
            entries.append([line])
            current = None
        elif line.startswith(("क्षेत्रफल", "खाता संख्या")):
            current = None
        elif current is not None:  # an entry wrapped onto the next line
            current.append(line)
    names = [NAME_END.split(" ".join(e))[0].strip() for e in entries]
    return [n for n in names if n]

def lookup(session, giscode, khasra):
    r = post(
        session,
        "rest/MapInfo/getPlotInfo",
        state=STATE,
        giscode=giscode,
        plotno=khasra,
        srcpage="viewmap",
    )
    if not r.text.strip():
        hint = " Sub-divided numbers (with /) may not be supported." if "/" in khasra else ""
        raise LookupFailed(f"Khasra '{khasra}' not found on this sheet.{hint}")
    try:
        info = r.json()["info"]
        names = owner_names(info)
    except (ValueError, LookupError, TypeError, AttributeError):
        raise LookupFailed("Portal sent an unexpected plot record.")
    if not names:
        raise LookupFailed("Plot found, but no owner name could be read from it.")
    return names

def run():
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "Mozilla/5.0",
            "Referer": BASE + "Viewmap/",
            "X-Requested-With": "XMLHttpRequest",
        }
    )
    try:
        session.get(BASE + "Viewmap/", timeout=TIMEOUT)  # sets cookies
    except requests.RequestException as e:
        raise LookupFailed(f"Could not reach the portal: {e}")

    codes = list(PRESET)
    for label in LEVELS[len(codes):]:  # only the levels not preset
        codes.append(choose(label, children(session, codes)))

    khasra = input("\nKhasra number: ").strip()
    if not re.fullmatch(r"[0-9]+(/[0-9]+)*", khasra):
        raise LookupFailed(f"Invalid khasra number: '{khasra}' (use e.g. 12 or 1256/287)")

    names = lookup(session, "".join(codes), khasra)
    print("\nOwner name:" if len(names) == 1 else "\nOwner names:")
    for name in names:
        print(name)

def main():
    # Windows terminals often default to an encoding that cannot print Hindi.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        run()
    except LookupFailed as e:
        sys.exit(f"Error: {e}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nCancelled.")
        

if __name__ == "__main__":
    main()