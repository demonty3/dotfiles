#!/bin/sh
''''exec "$HOME/.local/share/swiftbar-gcal/venv/bin/python" "$0" "$@" # '''
# The two lines above start this with the Python in ~/.local/share/swiftbar-gcal/venv,
# wherever the home folder is: sh runs the exec, and Python reads it as a string.
# <xbar.title>Google Calendar</xbar.title>
# <xbar.desc>A calendar icon in the menu bar; the coming week in the dropdown, each day and the fortnight a picture on hover.</xbar.desc>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
# <swiftbar.hideSwiftBar>true</swiftbar.hideSwiftBar>
# SwiftBar's own items are hidden so the whole menu fits a 900-point-tall screen without
# scrolling; Option-click the menu bar icon to see them.
# SwiftBar runs this every minute (the ".1m" in the filename) so the pictures' "now"
# line stays right, but it only asks Google every 10 minutes and draws from a cache
# between. The pictures are drawn on that run, not when the menu is clicked, so
# opening the menu costs nothing extra.
#
# Each private calendar is read from its "Secret address in iCal format". That
# address works like a password, so it is kept in the macOS Keychain, never in
# this file: click "Connect…" in the dropdown, or run  ./gcal.1m.py --setup Main
# Python and its libraries (icalendar, recurring-ical-events, Pillow for the
# picture) live in ~/.local/share/swiftbar-gcal/venv, outside this folder,
# because SwiftBar tries to run anything it finds in here.

import base64
import getpass
import html
import io
import json
import math
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

# ---------- Styling (same palette as claude-usage) ----------
# Colours are "lightmode,darkmode" pairs (SwiftBar picks per system theme).
MUTED = "#6B7280,#9CA3AF"   # past events, labels
MINT = "#047857,#34D399"    # happening now
AMBER = "#B45309,#FBBF24"   # needs attention
RED = "#DC2626,#F87171"     # deadlines
ROW = "font=Menlo size=12"
PLAIN = "emojize=false symbolize=false"   # show calendar text exactly as typed
# ---------- Settings ----------
# label (dropdown + Keychain name), which one to click in Google's settings page,
# public address (only for calendars anyone can read), colour
CALENDARS = [
    ("Main", "the first one, under your own name (not “Uni deadlines”)", None, None),
    ("Uni deadlines", "“Uni deadlines”", None, RED),
    ("UK holidays", "Holidays in the United Kingdom",
     "https://calendar.google.com/calendar/ical/en-gb.uk%23holiday%40group.v.calendar.google.com/public/basic.ics",
     MUTED),
]
DAYS = 7               # text list: today plus the next six
WEEKS = 2              # picture: this week and next, Monday to Sunday, days already gone included
FETCH_EVERY = 10 * 60  # seconds between trips to Google
ROW_MAX = 60           # characters of the event name shown in the dropdown

# With Google connected (./gcal.1m.py --google-setup), each calendar is read through Google's
# Calendar API instead, which also gives each event's colour; the iCal address stays as the
# fallback. Labels above, Google's calendar IDs here.
GOOGLE_IDS = {
    "Main": "primary",
    "Uni deadlines": "bf0855685b6e2b09e0532a3bfa943ac04efdbdc0e6fb4362f6131c758f180126@group.calendar.google.com",
    "UK holidays": "en-gb.uk#holiday@group.v.calendar.google.com",
}
# The colours Google Calendar shows for an event's colour choice (the API only gives a number,
# and its own colour table is the old pastel set): Lavender, Sage, Grape, Flamingo, Banana,
# Tangerine, Peacock, Graphite, Blueberry, Basil, Tomato.
EVENT_COLOURS = {"1": "#7986CB", "2": "#33B679", "3": "#8E24AA", "4": "#E67C73", "5": "#F6BF26",
                 "6": "#F4511E", "7": "#039BE5", "8": "#616161", "9": "#3F51B5", "10": "#0B8043",
                 "11": "#D50000"}
API = "https://www.googleapis.com/calendar/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/calendar.readonly"

KEYCHAIN = "swiftbar-gcal"
CACHE = Path.home() / "Library/Caches/swiftbar-gcal/events.json"
CACHE_VERSION = 3      # bump when what's cached changes shape; a cache from another version is refetched
GCAL = "https://calendar.google.com/calendar/r"
SETTINGS = "https://calendar.google.com/calendar/r/settings"
ME = Path(__file__).resolve()


# ---------- Fetching ----------

def address(cal):
    label, _, public, _ = cal
    if public:
        return public
    r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN, "-a", label, "-w"],
                       capture_output=True, text=True)
    return r.stdout.strip() or None


def download(url):
    # The address reaches curl on stdin, not the command line, so it never shows in `ps`.
    r = subprocess.run(["/usr/bin/curl", "-fsSL", "--max-time", "20", "-K", "-"],
                       input=f'url = "{url}"\n'.encode(), capture_output=True)
    if r.returncode:
        raise RuntimeError(r.stderr.decode().strip() or f"curl exit {r.returncode}")
    return r.stdout


# ---------- Google Calendar API (for colours) ----------
# The sign-in (an OAuth client and a refresh token) is kept in the Keychain, base64-wrapped so
# quotes in it can't upset `security`. Nothing here is written to disk.

def keychain_get(account):
    r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN, "-a", account, "-w"],
                       capture_output=True, text=True)
    try:
        return json.loads(base64.b64decode(r.stdout.strip())) if r.stdout.strip() else None
    except ValueError:
        return None


def keychain_put(account, value):
    blob = base64.b64encode(json.dumps(value).encode()).decode()
    subprocess.run(["/usr/bin/security", "-i"], capture_output=True, text=True,
                   input=f'add-generic-password -U -s {KEYCHAIN} -a "{account}"'
                         f' -l "SwiftBar calendar: {account}" -w "{blob}"\n')


def google_signed_in():
    return bool(keychain_get("google-client") and keychain_get("google-token"))


def post_form(url, fields):
    from urllib.request import Request, urlopen
    from urllib.parse import urlencode
    from urllib.error import HTTPError
    try:
        with urlopen(Request(url, data=urlencode(fields).encode()), timeout=20) as r:
            return json.loads(r.read())
    except HTTPError as err:
        body = err.read().decode(errors="replace")
        try:
            body = json.loads(body).get("error_description") or json.loads(body).get("error") or body
        except ValueError:
            pass
        raise RuntimeError(f"Google sign-in: {body}"[:200]) from None


def access_token():
    """A fresh short-lived access token from the stored refresh token."""
    client, token = keychain_get("google-client"), keychain_get("google-token")
    if not (client and token):
        raise RuntimeError("Google not connected")
    got = post_form(TOKEN_URL, {"client_id": client["client_id"], "client_secret": client["client_secret"],
                                "refresh_token": token["refresh_token"], "grant_type": "refresh_token"})
    return got["access_token"]


def api_get(path, token, **params):
    from urllib.request import Request, urlopen
    from urllib.parse import urlencode
    from urllib.error import HTTPError
    url = f"{API}{path}?{urlencode(params)}" if params else f"{API}{path}"
    try:
        with urlopen(Request(url, headers={"Authorization": f"Bearer {token}"}), timeout=20) as r:
            return json.loads(r.read())
    except HTTPError as err:
        try:
            msg = json.loads(err.read()).get("error", {}).get("message", "")
        except ValueError:
            msg = ""
        raise RuntimeError(f"Google Calendar API {err.code}: {msg}"[:200]) from None


def nearest_event_colour(hexs):
    """A calendar's own colour, as the nearest of Google's event colours. Calendars set long ago
    report an old pastel shade through the API; this brings them to what Google shows now."""
    import colorsys
    if not hexs or not re.fullmatch(r"#[0-9a-fA-F]{6}", hexs):
        return None
    if hexs.upper() in EVENT_COLOURS.values():
        return hexs.upper()

    def hls(h):
        return colorsys.rgb_to_hls(*(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)))
    h0, _, s0 = hls(hexs)
    if s0 < 0.15:
        return EVENT_COLOURS["8"]   # greyish: Graphite
    return min((c for k, c in EVENT_COLOURS.items() if k != "8"),
               key=lambda c: min(abs(hls(c)[0] - h0), 1 - abs(hls(c)[0] - h0)))


def google_events(cal_id, token, first_day, days, cal_colour):
    """The same event dicts expand() makes, from the Calendar API, each with its colour as `hex`."""
    def midnight(d):
        return datetime.combine(d, datetime.min.time()).astimezone()

    out, page = [], None
    while True:
        params = {"singleEvents": "true", "orderBy": "startTime", "maxResults": "2500",
                  "timeMin": midnight(first_day).isoformat(),
                  "timeMax": midnight(first_day + timedelta(days=days)).isoformat()}
        if page:
            params["pageToken"] = page
        got = api_get(f"/calendars/{quote(cal_id, safe='')}/events", token, **params)
        for ev in got.get("items", []):
            if ev.get("status") == "cancelled" or ev.get("eventType") == "workingLocation":
                continue
            s, e = ev.get("start", {}), ev.get("end", {})
            all_day = "date" in s
            if all_day:
                start, end = date.fromisoformat(s["date"]), date.fromisoformat(e["date"])
            else:
                start = datetime.fromisoformat(s["dateTime"].replace("Z", "+00:00")).astimezone()
                end = datetime.fromisoformat(e.get("dateTime", s["dateTime"]).replace("Z", "+00:00")).astimezone()
            out.append({
                "title": as_text(ev.get("summary")) or "(no title)",
                "start": start.isoformat(), "end": end.isoformat(), "all_day": all_day,
                "free": ev.get("transparency") == "transparent",
                "where": as_text(ev.get("location")),
                "notes": as_text(ev.get("description")),
                "hex": EVENT_COLOURS.get(ev.get("colorId", "")) or cal_colour,
            })
        page = got.get("nextPageToken")
        if not page:
            return out


def google_calendar_colours(token):
    """Each calendar's own colour in Google, by calendar ID ("primary" included)."""
    out = {}
    # Only a shade from Google's old calendar palette is moved to its modern equivalent; a colour
    # picked by hand is used as it is.
    legacy = {v["background"].lower() for v in api_get("/colors", token).get("calendar", {}).values()}
    for c in api_get("/users/me/calendarList", token, maxResults="250").get("items", []):
        bg = (c.get("backgroundColor") or "").lower()
        hexs = nearest_event_colour(bg) if bg in legacy else (bg.upper() or None)
        out[c["id"]] = hexs
        if c.get("primary"):
            out["primary"] = hexs
    return out


def as_text(value):
    """Calendar text with any HTML Google stored in it turned back into plain lines."""
    text = re.sub(r"<br\s*/?>|</p>|</div>|</li>", "\n", str(value or ""), flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def clock():
    """Local time now. Everything asks here, so a test can stand it still."""
    return datetime.now().astimezone()


def window(today):
    """First day and number of days to fetch: enough for the text list (DAYS from today) and
    for the picture (WEEKS from this Monday, so days already gone this week are included)."""
    monday = today - timedelta(days=today.weekday())
    stop = max(today + timedelta(days=DAYS), monday + timedelta(weeks=WEEKS))
    return monday, (stop - monday).days


def expand(ics, first_day, days):
    """Every event (repeats unrolled) from first_day for `days` days, as plain dicts."""
    import icalendar
    import recurring_ical_events

    def midnight(d):
        return datetime.combine(d, datetime.min.time()).astimezone()

    out = []
    found = recurring_ical_events.of(icalendar.Calendar.from_ical(ics))
    for ev in found.between(midnight(first_day), midnight(first_day + timedelta(days=days))):
        if str(ev.get("STATUS", "")).upper() == "CANCELLED":
            continue
        s = ev["DTSTART"].dt
        all_day = not isinstance(s, datetime)
        if "DTEND" in ev:
            e = ev["DTEND"].dt
        elif "DURATION" in ev:
            e = s + ev["DURATION"].dt
        else:
            e = s + timedelta(days=1) if all_day else s
        if not all_day:
            # Naive times count as local. Each time gets the offset in force on its own date,
            # so an event after the clocks change is not shown an hour out.
            s, e = s.astimezone(), e.astimezone()
        transp = str(ev.get("TRANSP", "")).upper()
        out.append({
            "title": as_text(ev.get("SUMMARY")) or "(no title)",
            "start": s.isoformat(), "end": e.isoformat(), "all_day": all_day,
            # Google writes TRANSP:TRANSPARENT when an event is set to show as "Free", OPAQUE for
            # "Busy". An all-day item only blocks its days when it says OPAQUE outright.
            "free": transp == "TRANSPARENT" or (all_day and transp != "OPAQUE"),
            "where": as_text(ev.get("LOCATION")),
            "notes": as_text(ev.get("DESCRIPTION")),
        })
    return out


def load(force=False):
    """The cached fortnight, refreshed from Google when it is stale (or forced)."""
    try:
        cache = json.loads(CACHE.read_text())
    except (OSError, ValueError):
        cache = {}
    today = clock().date()
    same_shape = cache.get("version") == CACHE_VERSION
    if (not force and same_shape and cache.get("day") == today.isoformat()
            and time.time() - cache.get("fetched", 0) < FETCH_EVERY):
        return cache

    # A cache written by an older version lacks days and fields the picture needs: not reused.
    old = cache.get("calendars", {}) if same_shape else {}
    first, days = window(today)

    # Google's API first (it carries colours); if it isn't connected or fails, the iCal address.
    token, colours, google_error = None, {}, None
    if google_signed_in():
        try:
            token = access_token()
            colours = google_calendar_colours(token)
        except Exception as err:
            token, google_error = None, str(err)[:200]

    def one(cal):
        label = cal[0]
        cal_id = GOOGLE_IDS.get(label)
        api_error = None
        if token and cal_id:
            try:
                return label, {"events": google_events(cal_id, token, first, days, colours.get(cal_id)),
                               "fetched": time.time(), "covers": [first.isoformat(), days], "via": "api"}
            except Exception as err:
                api_error = str(err)[:200]
        url = address(cal)
        if not url:
            return label, {"missing": True}
        try:
            return label, {"events": expand(download(url), first, days), "fetched": time.time(),
                           "covers": [first.isoformat(), days], "api_error": api_error}
        except Exception as err:
            # Offline or Google hiccup: keep showing the last good copy, and remember which days
            # it covers, so a day it never reached reads "not loaded" rather than free.
            kept = old.get(label, {})
            return label, {"events": kept.get("events", []), "fetched": kept.get("fetched"),
                           "covers": kept.get("covers"), "error": str(err)[:200]}

    with ThreadPoolExecutor() as pool:
        cache = {"version": CACHE_VERSION, "day": today.isoformat(), "fetched": time.time(),
                 "calendars": dict(pool.map(one, CALENDARS)),
                 "google": "on" if token else "error" if google_error else "off",
                 "google_error": google_error}
    CACHE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache))
    tmp.chmod(0o600)
    tmp.replace(CACHE)
    return cache


# ---------- Drawing ----------

def clean(text, limit=None):
    """Calendar text made safe for one SwiftBar line: no '|', no newlines, no leading dashes."""
    text = re.sub(r"\s+", " ", text.replace("|", "∣")).strip().lstrip("-").strip()
    if limit and len(text) > limit:
        text = text[:limit - 1].rstrip() + "…"
    return text


def length(td):
    mins = round(td.total_seconds() / 60)
    h, m = divmod(mins, 60)
    return f"{h}h {m}m" if h and m else f"{h}h" if h else f"{m}m"


def day_name(d):
    return f"{d:%a} {d.day} {d:%b}"


def day_link(d):
    return f"{GCAL}/day/{d.year}/{d.month}/{d.day}"


def week_link(d):
    return f"{GCAL}/week/{d.year}/{d.month}/{d.day}"


def events_from(cache):
    out = []
    for label, _, _, colour in CALENDARS:
        for ev in cache.get("calendars", {}).get(label, {}).get("events", []):
            parse = date.fromisoformat if ev["all_day"] else datetime.fromisoformat
            out.append({**ev, "start": parse(ev["start"]), "end": parse(ev["end"]),
                        "cal": label, "colour": colour, "hex": ev.get("hex")})
    return out


def on_day(ev, d, now):
    if ev["all_day"]:
        return ev["start"] <= d < ev["end"]
    began = ev["start"].date()
    # Something that started before midnight also shows under each later day it runs into,
    # so a day's list explains every busy stretch in its free times.
    return began == d or (began < d and ev["end"] > datetime.combine(d, datetime.min.time()).astimezone())


def row(e, d, now, pre=""):
    """One event; `pre` is the submenu depth it sits at ("--" inside a day's row)."""
    if e["all_day"]:
        when, past, live = "all day", False, False
        last = e["end"] - timedelta(days=1)
        span = day_name(e["start"]) + (f" – {day_name(last)}" if last > e["start"] else "") + ", all day"
    else:
        when = f"{e['start']:%H:%M}–{e['end']:%H:%M}"
        past, live = e["end"] <= now, e["start"] <= now < e["end"]
        span = f"{day_name(e['start'])}, {when} ({length(e['end'] - e['start'])})"
    # A calendar given its own colour here (deadlines red, holidays grey) keeps it; anything
    # else is shown in its Google colour, when Google is connected.
    colour = MUTED if past else MINT if live else e["colour"] or e.get("hex")
    title = clean(e["title"], ROW_MAX)
    print(f"{pre}{when:<11}  {title}{'  ← now' if live else ''} | {ROW} {PLAIN}"
          + (f" color={colour}" if colour else ""))

    # Hovering an event opens these details beside it.
    sub = pre + "--"
    if title != clean(e["title"]):
        print(f"{sub}{clean(e['title'], 90)} | {PLAIN}")
    print(f"{sub}{span} | {PLAIN}")
    if e["where"]:
        print(f"{sub}{clean(e['where'], 70)} | sfimage=mappin.and.ellipse {PLAIN}"
              f" href=https://maps.apple.com/?q={quote(e['where'])}")
    for line in [l for l in map(clean, e["notes"].splitlines()) if l][:4]:
        link = f" href={line}" if re.fullmatch(r"https?://\S+", line) else ""
        print(f"{sub}{clean(line, 80)} | color={MUTED} size=12 {PLAIN}{link}")
    print(f"{sub}{e['cal']} calendar | sfimage=calendar color={MUTED} size=12")
    print(f"{sub}Open in Google Calendar | sfimage=arrow.up.right.square href={day_link(d)}")


def hhmm(h):
    m = round(h * 60)
    return f"{m // 60 % 24:02d}:{m % 60:02d}"


def free_slots(stretches, d, now, least=15):
    """Free stretches between H0 and H1 (today: from now) of at least `least` minutes, as
    "08:00–11:00" text. Uses the picture's busy stretches, so "Free" events don't block."""
    t = H0 if d > now.date() else min(max(H0, now.hour + now.minute / 60), H1)
    out = []
    for s, e in stretches + [[H1, H1]]:
        s = min(s, H1)
        if s - t >= least / 60:
            out.append(f"{hhmm(t)}–{hhmm(s)}")
        t = max(t, min(e, H1))
    return out


def free_line(stretches, d, now, items):
    """A day's free time in words."""
    if not items:
        return "Free all day"
    slots = free_slots(stretches, d, now)
    if slots:
        return f"Free {', '.join(slots)}"
    gone = d == now.date() and now.hour + now.minute / 60 >= H0
    return f"No free time {'left today' if gone else f'{H0:02d}:00–{H1:02d}:00'}"


def day_row(i, d, events, pieces, chips, now, pal, unknown=False):
    """One row per day; hovering it opens a small picture of that day, with its events' details
    one row further in."""
    name = ("Today · " if i == 0 else "Tomorrow · " if i == 1 else "") + day_name(d)
    if unknown:   # never fetched: say so rather than look free
        print(f'{name} | sfimage=questionmark.circle sfcolor={AMBER} badge="not loaded"')
        print(f"--Not loaded yet: Google couldn't be reached since this day came into view | color={MUTED} {PLAIN}")
        print(f"--Open this day in Google Calendar | sfimage=arrow.up.right.square href={day_link(d)}")
        return
    items = sorted((e for e in events if on_day(e, d, now)),
                   key=lambda e: (not e["all_day"], str(e["start"])))
    stretches = busy(pieces)
    n = sum(not e["all_day"] for e in items)
    hours = free_hours(stretches, d, now)
    summary = (f"{n} event{'' if n == 1 else 's'} · " if n else "") + f"{hours}h free"
    mark = (f"sfimage=exclamationmark.circle.fill sfcolor={RED}" if any(e["colour"] == RED for e in items)
            else f"sfimage=calendar sfcolor={MUTED}")
    # The badge is SwiftBar's muted text at the right of a row; quoted because it has spaces.
    print(f'{name} | {mark} badge="{summary}"')
    free = free_line(stretches, d, now, items)
    try:
        print("--" + menu_image(day_box(name, d, pieces, chips, free, hours, now, pal), day_link(d)))
    except Exception:   # never let a picture take the rest of the menu down with it
        print(f"--{free} | color={MINT if free.startswith('Free') else MUTED} {PLAIN}")
    if items:
        print("--Event details | sfimage=list.bullet")
        for e in items:
            row(e, d, now, "----")
    print(f"--Open this day in Google Calendar | sfimage=arrow.up.right.square href={day_link(d)}")


def legend():
    """The key to the picture's colours, as a row of its own to keep the picture short."""
    def pair(key):
        return ",".join("#%02X%02X%02X" % pal[key] for pal in (PIC_LIGHT, PIC_DARK))
    print("What the colours mean | sfimage=questionmark.circle")
    for sf, colour_, text in [
        ("square.fill", pair("event"), "Solid block: busy, in its Google colour (blue until Google is connected)"),
        ("square", pair("event"), "Outline: optional, set to “Free” in Google, not counted as busy"),
        ("square.fill", RED, "Red strip at the top of a day: uni deadline"),
        ("square.fill", MUTED, "Grey strip: any other all-day item"),
        ("minus", pair("now"), "Orange line: now. Faded: already over"),
        ("clock", MUTED, f"“Nh free”: whole free hours between {H0:02d}:00 and {H1:02d}:00 still to come"),
        ("chart.bar", MUTED, f"“Nh booked”: busy hours that week between {H0:02d}:00 and {H1:02d}:00"),
    ]:
        print(f"--{text} | sfimage={sf} sfcolor={colour_} {PLAIN}")


# ---------- Picture: this week above next, like a calendar's week view ----------
# Drawn at twice its size in pixels and saved as 144 dpi, so macOS shows it at its size in
# points and it stays sharp on a Retina screen. Only the copy that suits the Mac's appearance
# right now is drawn (see palette()), so a switch shows within a minute.

SFNS = "/System/Library/Fonts/SFNS.ttf"   # San Francisco, the Mac's own font
X = 2                  # pixels per point
H0, H1 = 8, 22         # hours shown, top to bottom
HOUR = 13              # points per hour
COLW, GAP = 76, 2      # width of a day column, and the gap between columns
LEFT, EDGE = 40, 16    # left edge of the first column (hour labels sit left of it), outer margin
TOP, HEAD, CHIP = 10, 18, 12.5   # top margin, title and day-name rows, one all-day item's row
FOOT, WEEK_GAP = 14, 6           # the "Nh free" row under each week, and the space after it
LINE = 9.5             # points per line of an event's name
GONE = 0.55            # how far past events fade into the background (0 not at all, 1 vanished)
BOX_W, BOX_HOUR = 240, 20      # a day's hover box: points wide, points per hour
BOX_LEFT, BOX_EDGE = 30, 10    # left edge of its hours (labels sit left of it), outer margin
BOX_PAD = 5                    # clear space above its hours, so "08" touches nothing

# RGB colours. Dark is the approved mock-up; light follows the Mac's light menus. A "_gone" key
# replaces the usual fade where fading towards a white background would leave text unreadable.
PIC_DARK = {
    "panel": (38, 38, 40), "text": (236, 236, 240), "muted": (150, 150, 158),
    "column": (50, 50, 54), "weekend": (44, 44, 47), "grid": (66, 66, 72),
    "today": (10, 132, 255), "on_today": (236, 236, 240), "now": (255, 159, 10),
    "roomy": (120, 220, 150),   # "13h free" on a mostly free day
    "event": (10, 132, 255), "on_event": (255, 255, 255), "event_free": (170, 205, 255),
    "due": (255, 69, 58), "on_due": (255, 255, 255), "due_free": (255, 170, 164),
    "due_chip": (136, 52, 47), "on_due_chip": (255, 214, 210),
    "chip": (70, 70, 76), "on_chip": (205, 205, 212),
}
PIC_LIGHT = {
    "panel": (252, 252, 253), "text": (29, 29, 31), "muted": (110, 110, 116),
    "column": (242, 242, 245), "weekend": (235, 235, 239), "grid": (200, 200, 208),
    "today": (0, 122, 255), "on_today": (255, 255, 255), "now": (255, 149, 0),
    "roomy": (36, 138, 61),
    "event": (0, 122, 255), "on_event": (255, 255, 255), "event_free": (0, 95, 204),
    "on_event_gone": (35, 85, 150), "event_free_gone": (95, 140, 200),
    "due": (255, 59, 48), "on_due": (255, 255, 255), "due_free": (200, 40, 30),
    "on_due_gone": (150, 45, 40), "due_free_gone": (215, 120, 112),
    "due_chip": (255, 222, 219), "on_due_chip": (168, 28, 20),
    "chip": (228, 228, 233), "on_chip": (66, 66, 72),
}

_fonts = {}
_glyphs = {}


def palette():
    """The colours that suit the Mac's appearance right now. SwiftBar's own "image=light,dark"
    pair can't be used: version 2.1.1 shows them the wrong way round in dropdown menus."""
    r = subprocess.run(["/usr/bin/defaults", "read", "-g", "AppleInterfaceStyle"],
                       capture_output=True, text=True)
    return PIC_DARK if r.stdout.strip() == "Dark" else PIC_LIGHT


def font(pt, weight="Regular"):
    from PIL import ImageFont

    if (pt, weight) not in _fonts:
        f = ImageFont.truetype(SFNS, round(pt * X))
        f.set_variation_by_name(weight)
        _fonts[pt, weight] = f
    return _fonts[pt, weight]


def mix(c, toward, k):
    return tuple(round(a + (b - a) * k) for a, b in zip(c, toward))


def colour(pal, key, gone=False, k=GONE):
    """A palette colour; for something already over, faded into the background."""
    if not gone:
        return pal[key]
    return pal.get(key + "_gone") or mix(pal[key], pal["panel"], k)


def rgb(hexs):
    """'#8E24AA' as (142, 36, 170); None stays None."""
    if not hexs or not re.fullmatch(r"#[0-9a-fA-F]{6}", hexs):
        return None
    return tuple(int(hexs[i:i + 2], 16) for i in (1, 3, 5))


def light(c):
    r, g, b = (v / 255 for v in c)
    return 0.299 * r + 0.587 * g + 0.114 * b > 0.62


def google_inks(pal, hue, gone):
    """For an event in its Google colour: (block fill, text on the block, outline, text for an
    outlined "Free" event), faded like the rest when it's over."""
    dark = pal is PIC_DARK
    fill = mix(hue, pal["panel"], 0.12) if dark else hue   # a touch softer at night, as Google is
    on = (29, 29, 31) if light(fill) else (255, 255, 255)
    line = hue
    # Text straight on the background: lightened at night, darkened by day if it's a pale colour.
    text = mix(hue, (255, 255, 255), 0.35) if dark else mix(hue, (0, 0, 0), 0.35) if light(hue) else hue
    if gone:
        fill, line = mix(fill, pal["panel"], GONE), mix(line, pal["panel"], GONE)
        on, text = mix(on, fill, 0.35), mix(text, pal["panel"], 0.45)
    return fill, on, line, text


def chip_inks(pal, red, google, gone):
    """(fill, text) for one all-day item's chip: deadlines red, others in their Google colour
    when known, else grey."""
    if google and not red:
        fill, on, _, _ = google_inks(pal, google, False)
        if gone:
            fill = mix(fill, pal["panel"], 0.5)
            on = mix(on, fill, 0.35)
        return fill, on
    key = "due_chip" if red else "chip"
    return colour(pal, key, gone, 0.5), colour(pal, "on_" + key, gone, 0.5)


def drawable(text):
    """Calendar text on one line, minus characters the font has no shape for (emoji, say),
    which would otherwise print as empty boxes. ('|' is fine here: this is a picture.)"""
    from PIL import Image, ImageDraw

    def shape(ch):
        im = Image.new("L", (40, 40))
        ImageDraw.Draw(im).text((4, 4), ch, font=font(10), fill=255)
        return im.tobytes()

    if not _glyphs:
        _glyphs[None] = shape("\U0010FFFD")   # a character no font has: the "missing" box
    keep = []
    for ch in re.sub(r"\s+", " ", text):
        if not ch.isascii() and ch not in _glyphs:
            _glyphs[ch] = shape(ch) != _glyphs[None]
        if ch.isascii() or _glyphs[ch]:
            keep.append(ch)
    return re.sub(r" +", " ", "".join(keep)).strip()


class Canvas:
    """A rounded panel w × h points, drawn at X pixels per point."""

    def __init__(self, w, h, panel):
        from PIL import Image, ImageDraw

        self.img = Image.new("RGBA", (round(w * X), round(h * X)), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.img)
        self.d.rounded_rectangle([0, 0, w * X - 1, h * X - 1], 12 * X, fill=panel)

    def rect(self, x0, y0, x1, y1, r=3, fill=None, outline=None, width=1):
        self.d.rounded_rectangle([x0 * X, y0 * X, max(x0, x1) * X, max(y0, y1) * X], r * X,
                                 fill=fill, outline=outline, width=round(width * X))

    def line(self, x0, y, x1, fill):
        self.d.line([x0 * X, y * X, x1 * X, y * X], fill=fill, width=1)

    def dot(self, x, y, r, fill):
        self.d.ellipse([(x - r) * X, (y - r) * X, (x + r) * X, (y + r) * X], fill=fill)

    def text(self, x, y, s, f, fill, anchor="la"):
        self.d.text((x * X, y * X), s, font=f, fill=fill, anchor=anchor)

    def width(self, s, f):
        return self.d.textlength(s, font=f) / X

    def fit(self, s, f, maxw, lines):
        """s word-wrapped into at most `lines` lines of maxw points. The last line takes whatever
        is left and, like a browser, is cut mid-word with … if it doesn't fit."""
        words, out, i = s.split(), [], 0
        while i < len(words) and len(out) < lines - 1:
            cur, i = words[i], i + 1
            while i < len(words) and self.width(f"{cur} {words[i]}", f) <= maxw:
                cur, i = f"{cur} {words[i]}", i + 1
            out.append(cur)
        if i < len(words):
            out.append(" ".join(words[i:]))
        for j, line in enumerate(out):
            w = self.width(line, f)
            if w > maxw:   # the last line, or one word too long for any line: cut there
                line = line[:int(len(line) * maxw / w) + 1]
                while line and self.width(line.rstrip() + "…", f) > maxw:
                    line = line[:-1]
                out = out[:j] + [line.rstrip() + "…"]
                break
        return out


def fortnight(events, now):
    """The picture's days, Monday this week to Sunday next, and what falls on each.
    Timed events become pieces (from, to, title, free, red, over, whole, hue), in hours after
    midnight and cut at midnight, so a late night shows on both days; hue is the event's Google
    colour as RGB, or None to use the palette's. All-day items become (title, red, hue);
    one set to "Busy" also adds a whole-day piece, so the day counts as taken."""
    monday = now.date() - timedelta(days=now.weekday())
    days = [monday + timedelta(days=i) for i in range(7 * WEEKS + 1)]
    mids = [datetime.combine(d, datetime.min.time()).astimezone() for d in days]
    days.pop()
    timed, allday = {d: [] for d in days}, {d: [] for d in days}

    def hours(t):
        t = t.astimezone()
        return t.hour + t.minute / 60 + t.second / 3600

    for e in events:
        red = e["colour"] == RED   # a calendar shown red in the list (Uni deadlines) is red here
        hue = None if red else rgb(e.get("hex"))   # its Google colour, when Google is connected
        title = e["title"]
        if e["all_day"]:
            for i, d in enumerate(days):
                if e["start"] <= d < e["end"]:
                    allday[d].append((title, red, hue))
                    if not e.get("free", True):
                        timed[d].append((0, 24, title, False, red, mids[i + 1] <= now, True, hue))
            continue
        for i, d in enumerate(days):
            a, b = max(e["start"], mids[i]), min(e["end"], mids[i + 1])
            if a > b or a == mids[i + 1] or (a == b and a != e["start"]):
                continue   # not on this day (an event with no length belongs where it starts)
            timed[d].append((0 if a == mids[i] else hours(a), 24 if b == mids[i + 1] else hours(b),
                             title, e.get("free", False), red, b <= now, False, hue))
    return days, timed, allday


def loaded(cache, d):
    """Whether every connected calendar's last good copy reaches day d."""
    for info in cache.get("calendars", {}).values():
        if info.get("missing"):
            continue
        first, n = info.get("covers") or (None, 0)
        if not first or not date.fromisoformat(first) <= d < date.fromisoformat(first) + timedelta(days=n):
            return False
    return True


def busy(pieces):
    """A day's busy stretches in hours, overlaps joined; events marked free left out."""
    out = []
    for s, e in sorted((p[0], p[1]) for p in pieces if not p[3] and p[1] > p[0]):
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def free_hours(stretches, d, now):
    """Whole clock hours between H0 and H1, not yet begun, with nothing busy in them."""
    first = H0 if d > now.date() else max(H0, math.ceil(now.hour + now.minute / 60))
    return sum(1 for h in range(first, H1) if not any(s < h + 1 and e > h for s, e in stretches))


def booked(stretches):
    return sum(max(0, min(e, H1) - max(s, H0)) for s, e in stretches)


def lanes(spans):
    """Side-by-side places for blocks that overlap: (lane, lanes) for each (top, bottom) span,
    in the order given. Blocks that overlap, directly or through a third, share the column's
    width; each takes the leftmost lane clear at its top, so none hides another."""
    place, group, ends, low = {}, [], [], 0
    for i in sorted(range(len(spans)), key=lambda i: (spans[i][0], -spans[i][1])):
        top, bottom = spans[i]
        if group and top >= low:   # clear of the group so far: settle that group's width
            place.update({j: (place[j], len(ends)) for j in group})
            group, ends = [], []
        lane = next((k for k, end in enumerate(ends) if end <= top), len(ends))
        if lane == len(ends):
            ends.append(bottom)
        else:
            ends[lane] = bottom
        place[i] = lane
        low = max(low, bottom) if group else bottom
        group.append(i)
    place.update({j: (place[j], len(ends)) for j in group})
    return [place[i] for i in range(len(spans))]


def column(c, x0, gy, d, pieces, now, pal, w=COLW, hour=HOUR, f=None, line=LINE, least=6.5, clocks=False):
    """One day's hours: background, hour lines, events at their true times, the "now" line, then
    the names on top, so the line never hides them. The week view and a day's hover box both draw
    with this; `clocks` starts each name with its times, for the box, which has the room."""
    today, now_h = now.date(), now.hour + now.minute / 60
    f = f or font(8.5, "Semibold")
    gh = (H1 - H0) * hour
    bg = pal["weekend"] if d.weekday() >= 5 else pal["column"]
    dim = mix(bg, pal["panel"], 0.45)
    c.rect(x0, gy, x0 + w, gy + gh, 3, fill=dim if d < today else bg)
    whole = [p for p in pieces if p[6]]
    if whole:   # an all-day item set to "Busy" in Google: the whole day is taken
        tint = (google_inks(pal, whole[0][7], d < today)[0] if whole[0][7]
                else colour(pal, "due" if whole[0][4] else "event", d < today))
        c.rect(x0, gy, x0 + w, gy + gh, 3, fill=mix(tint, bg, 0.7))
    if d == today and now_h > H0:   # the part of today already gone
        c.rect(x0, gy, x0 + w, gy + (min(now_h, H1) - H0) * hour, 3, fill=dim)
    for h in range(H0 + 1, H1):
        c.line(x0, gy + (h - H0) * hour, x0 + w, mix(pal["grid"], bg, 0.55))

    # Events at their true times; anything short still shows as a thin bar.
    shown = [p for p in pieces if not p[6] and p[0] < H1 and (p[1] > H0 or p[0] == p[1] == H0)]
    spans, labels = [], []   # names go on last, over the "now" line, so it never hides them
    for s, e, *_ in shown:
        top = gy + (max(s, H0) - H0) * hour + 0.75
        bottom = max(gy + (min(e, H1) - H0) * hour - 0.75, top + 2.5)
        if bottom > gy + gh:   # a short one just before H1: keep it inside the grid
            top, bottom = gy + gh - 2.5, gy + gh
        spans.append((top, bottom))
    for (s, e, t, free, red, over, _, google), (top, bottom), (lane, n) in zip(shown, spans, lanes(spans)):
        xa, xb = x0 + lane * w / n, x0 + (lane + 1) * w / n
        hue, t = "due" if red else "event", drawable(t)
        if google:   # the event's own colour in Google
            fill, on, edge, text = google_inks(pal, google, over)
        else:
            fill, on = colour(pal, hue, over), colour(pal, "on_" + hue, over)
            edge, text = fill, colour(pal, hue + "_free", over)
        if free:   # marked "Free" in Google: an outline, and not counted busy
            c.rect(xa + 1.6, top + 0.6, xb - 1.6, bottom - 0.6, 3, outline=edge, width=1.2)
            ink = text
            t = re.sub(r"^\(optional\)\s*", "", t, flags=re.I)   # the outline says it
        else:
            c.rect(xa + 1, top, xb - 1, bottom, 3, fill=fill)
            ink = on
        if clocks:
            t = f"{hhmm(s)}–{hhmm(e)} {t}"
        room = bottom - top - 1.5
        if room >= line:
            for j, s_ in enumerate(c.fit(t, f, xb - xa - 8, int(room // line))):
                labels.append((xa + 4, top + 1 + j * line, s_, f, ink))
        elif room >= least:   # about 45 minutes in the week view: one line, centred
            for s_ in c.fit(t, f, xb - xa - 8, 1):
                labels.append((xa + 4, (top + bottom) / 2, s_, f, ink, "lm"))
        elif clocks and bottom + line <= gy + gh and not any(
                o != (top, bottom) and o[0] < bottom + line and o[1] > bottom for o in spans):
            # In the box, a bar too thin to hold its name has it just underneath, if nothing is there.
            for s_ in c.fit(t, f, xb - xa - 8, 1):
                labels.append((xa + 4, bottom + 0.5, s_, f, colour(pal, "text", over)))

    if d == today and H0 <= now_h < H1:
        yy = gy + (now_h - H0) * hour
        c.rect(x0 - 1, yy - 1, x0 + w + 1, yy + 1, 1, fill=pal["now"])
        c.dot(x0 - 1, yy, 3, pal["now"])
    for args in labels:
        c.text(*args)


def draw(days, timed, allday, now, pal, unknown=frozenset()):
    """The picture in palette pal, as a Canvas. Days in `unknown` were never fetched (Google
    unreachable since they came into view) and say so instead of looking free."""
    today = now.date()
    weeks = [days[i:i + 7] for i in range(0, len(days), 7)]
    title, head = font(12.5, "Semibold"), font(11, "Semibold")
    small, tiny = font(9.5, "Medium"), font(8.5, "Semibold")
    strips = [min(2, max(len(allday[d]) for d in wk)) for wk in weeks]   # all-day rows per week
    gh = (H1 - H0) * HOUR
    W = LEFT + 7 * COLW + 6 * GAP + EDGE
    # Per week: title row, day names, all-day strip, hours grid, "Nh free" row. At most 540
    # points tall, so it fits the screen when it opens beside its row (see render()).
    H = TOP + sum(2 * HEAD + (n * CHIP + 2 if n else 0) + gh + FOOT for n in strips) \
        + WEEK_GAP * len(weeks)
    c = Canvas(W, H, pal["panel"])

    y = TOP
    for wi, wk in enumerate(weeks):
        stretches = {d: busy(timed[d]) for d in wk}
        a, b = wk[0], wk[-1]
        span = f"{a.day} – {b.day} {b:%b}" if a.month == b.month else f"{a.day} {a:%b} – {b.day} {b:%b}"
        hours_booked = int(sum(booked(stretches[d]) for d in wk) + 0.5)
        gaps = sum(d in unknown for d in wk)
        status = ("not loaded" if gaps == len(wk) else
                  f"{hours_booked}h booked" + ("  ·  not all loaded" if gaps else ""))
        c.text(EDGE, y + HEAD / 2, "This week" if wi == 0 else "Next week", title, pal["text"], "lm")
        c.text(W - EDGE, y + HEAD / 2, f"{span}  ·  {status}", font(10.5), pal["muted"], "rm")
        y += HEAD

        # Day names, today's on a pill.
        for i, d in enumerate(wk):
            x0 = LEFT + i * (COLW + GAP)
            label = f"{d:%a} {d.day}"
            if d == today:
                tw = c.width(label, head)
                c.rect(x0 + COLW / 2 - tw / 2 - 7, y + HEAD / 2 - 8, x0 + COLW / 2 + tw / 2 + 7,
                       y + HEAD / 2 + 8, 8, fill=pal["today"])
            ink = pal["on_today"] if d == today else pal["text"] if d > today else pal["muted"]
            c.text(x0 + COLW / 2, y + HEAD / 2, label, head, ink, "mm")
        y += HEAD

        # All-day strip: deadlines first; more than two shows the first and "+n more".
        if strips[wi]:
            for i, d in enumerate(wk):
                x0 = LEFT + i * (COLW + GAP)
                chips = sorted(allday[d], key=lambda t: not t[1])
                for j, (t, red, google) in enumerate(chips if len(chips) <= 2 else chips[:1]):
                    fill, ink = chip_inks(pal, red, google, d < today)
                    c.rect(x0 + 1, y + j * CHIP, x0 + COLW - 1, y + j * CHIP + 11.5, 3, fill=fill)
                    for s in c.fit(drawable(t), tiny, COLW - 8, 1):
                        c.text(x0 + 4, y + j * CHIP + 6, s, tiny, ink, "lm")
                if len(chips) > 2:
                    c.text(x0 + 4, y + CHIP + 6, f"+{len(chips) - 1} more", tiny, pal["muted"], "lm")
            y += strips[wi] * CHIP + 2

        # The hours grid, one column a day.
        gy = y
        for h in range(H0, H1 + 1, 2):
            c.text(LEFT - 6, gy + (h - H0) * HOUR, f"{h:02d}", small, pal["muted"], "rm")
        for i, d in enumerate(wk):
            x0 = LEFT + i * (COLW + GAP)
            column(c, x0, gy, d, timed[d], now, pal)
            if d in unknown:
                c.text(x0 + COLW / 2, gy + gh / 2, "not loaded", small, pal["muted"], "mm")
                c.text(x0 + COLW / 2, gy + gh + FOOT / 2, "? free", small, pal["muted"], "mm")
            elif d >= today:
                n = free_hours(stretches[d], d, now)
                c.text(x0 + COLW / 2, gy + gh + FOOT / 2, f"{n}h free", small,
                       pal["roomy"] if n >= 10 else pal["muted"], "mm")
        y = gy + gh + FOOT + WEEK_GAP
    # (The key to the colours is a menu row, "What the colours mean", to keep this short.)
    return c


def day_box(name, d, pieces, chips, free, hours, now, pal):
    """One day on its own, shown when its row is hovered: the week view's column, wide enough to
    read every name and its times, with the day's free time in words underneath. As a Canvas."""
    chips = sorted(chips, key=lambda t: not t[1])
    shown = chips if len(chips) <= 3 else chips[:2]
    note, tiny = font(10.5, "Medium"), font(9, "Semibold")
    wide = BOX_W - 2 * BOX_EDGE
    words = Canvas(BOX_W, 40, pal["panel"]).fit(free, note, wide, 4)
    strip = (len(shown) + (len(shown) < len(chips))) * 15 + (3 if chips else 0)
    gh = (H1 - H0) * BOX_HOUR
    c = Canvas(BOX_W, TOP + HEAD + strip + BOX_PAD + gh + 10 + len(words) * 13.5 + 8, pal["panel"])

    y = TOP
    c.text(BOX_EDGE, y + HEAD / 2, name, font(12.5, "Semibold"), pal["text"], "lm")
    c.text(BOX_W - BOX_EDGE, y + HEAD / 2, f"{hours}h free", font(10.5),
           pal["roomy"] if hours >= 10 else pal["muted"], "rm")
    y += HEAD
    for j, (t, red, google) in enumerate(shown):
        fill, ink = chip_inks(pal, red, google, False)
        c.rect(BOX_EDGE, y + j * 15, BOX_W - BOX_EDGE, y + j * 15 + 13.5, 3, fill=fill)
        for s in c.fit(drawable(t), tiny, wide - 10, 1):
            c.text(BOX_EDGE + 5, y + j * 15 + 7, s, tiny, ink, "lm")
    if len(shown) < len(chips):
        c.text(BOX_EDGE + 5, y + len(shown) * 15 + 7, f"+{len(chips) - len(shown)} more", tiny, pal["muted"], "lm")
    y += strip + BOX_PAD

    for h in range(H0, H1 + 1):
        c.text(BOX_LEFT - 5, y + (h - H0) * BOX_HOUR, f"{h:02d}", font(9.5, "Medium"), pal["muted"], "rm")
    column(c, BOX_LEFT, y, d, pieces, now, pal, w=BOX_W - BOX_LEFT - BOX_EDGE, hour=BOX_HOUR,
           f=font(9.5, "Semibold"), line=11.5, least=5.5, clocks=True)
    y += gh + 10
    for j, s in enumerate(words):
        c.text(BOX_EDGE, y + j * 13.5, s, note, pal["roomy"] if free.startswith("Free") else pal["muted"])
    return c


def png(c):
    """A finished Canvas as base64 PNG."""
    out = io.BytesIO()
    # Plain zlib level 6: optimize=True was tried and took 5x longer for a file 2% larger.
    c.img.save(out, "PNG", dpi=(72 * X, 72 * X))
    return base64.b64encode(out.getvalue()).decode()


def menu_image(c, link):
    """A finished Canvas as a SwiftBar line; clicking it opens `link`. Its size has to be stated:
    otherwise SwiftBar 2.1.1 shrinks any menu picture to 16 points on macOS 26 and later."""
    w, h = c.img.size
    return f"| image={png(c)} width={w / X:g} height={h / X:g} href={link}"


def picture(days, timed, allday, now, pal, unknown=frozenset()):
    """The SwiftBar line for the picture. Clicking it opens this week in Google Calendar."""
    try:
        return menu_image(draw(days, timed, allday, now, pal, unknown), week_link(now.date()))
    except Exception as err:   # never let the picture take the text list down with it
        return (f"Couldn't draw the calendar picture | sfimage=exclamationmark.triangle color={AMBER}\n"
                f"--{clean(str(err), 90)} | color={MUTED} size=12 {PLAIN}")


def render(cache):
    # The menu itself is only rows. The fortnight's picture opens beside its own row: leading
    # the menu at full size it took 60% of the screen's height.
    now = clock()
    events = events_from(cache)
    days, timed, allday = fortnight(events, now)
    listed = [now.date() + timedelta(days=i) for i in range(DAYS)]
    unknown = {d for d in set(days) | set(listed) if not loaded(cache, d)}

    pal = palette()
    print("| sfimage=calendar")
    print("---")
    for i, d in enumerate(listed):
        day_row(i, d, events, timed[d], allday[d], now, pal, d in unknown)

    print("---")
    calendars = cache.get("calendars", {})
    for label, _, public, _ in CALENDARS:
        info = calendars.get(label, {})
        setup = f"bash={ME} param1=--setup param2={label.replace(' ', '_')} terminal=true"
        if info.get("missing"):
            print(f"Connect your {label} calendar… | sfimage=link color={AMBER} {setup}")
        elif info.get("error"):
            seen = info.get("fetched") and datetime.fromtimestamp(info["fetched"])
            when = seen and (f"{seen:%H:%M}" if seen.date() == now.date()
                             else f"{seen:%a} {seen.day} {seen:%b}, {seen:%H:%M}")
            copy = f", showing the {when} copy" if seen else ""
            print(f"{label}: couldn't load{copy} | sfimage=exclamationmark.triangle color={AMBER}")
            print(f"--{clean(info['error'], 90)} | color={MUTED} size=12 {PLAIN}")
            if not public:
                print(f"--Reconnect {label}… | sfimage=link {setup}")
    google_setup = f"bash={ME} param1=--google-setup terminal=true"
    api_errors = [i.get("api_error") for i in calendars.values() if i.get("api_error")]
    if cache.get("google") == "error" or api_errors:
        print(f"Google colours: couldn't load, showing plain colours | sfimage=exclamationmark.triangle color={AMBER}")
        print(f"--{clean(cache.get('google_error') or api_errors[0], 90)} | color={MUTED} size=12 {PLAIN}")
        print(f"--Reconnect Google… | sfimage=link {google_setup}")
    print("This week and next | sfimage=calendar")
    for line in picture(days, timed, allday, now, pal, unknown).splitlines():
        print(f"--{line}")
    print(f"Open Google Calendar | sfimage=arrow.up.right.square href={GCAL}")
    legend()
    print("More | sfimage=ellipsis.circle")
    print(f"--Refresh now | sfimage=arrow.clockwise bash={ME} param1=--refresh terminal=false refresh=true")
    if cache.get("google") == "off":
        print(f"--Show Google's event colours… | sfimage=paintpalette {google_setup}")
    elif cache.get("google") == "on":
        print(f"--Reconnect Google (event colours)… | sfimage=paintpalette {google_setup}")
    reconnect = [c for c in CALENDARS if not c[2] and not calendars.get(c[0], {}).get("missing")]
    if reconnect:
        print("--Reconnect a calendar | sfimage=gearshape")
        for label, *_ in reconnect:
            print(f"----{label}… | bash={ME} param1=--setup param2={label.replace(' ', '_')} terminal=true")
    if cache.get("fetched"):
        print(f"--Updated {datetime.fromtimestamp(cache['fetched']):%H:%M} | color={MUTED} size=11")


# ---------- One-off setup (runs in Terminal) ----------

def remember(label, url):
    # Sent to `security` on stdin so the address never appears in `ps` either.
    subprocess.run(["/usr/bin/security", "-i"], capture_output=True, text=True,
                   input=f'add-generic-password -U -s {KEYCHAIN} -a "{label}"'
                         f' -l "SwiftBar calendar: {label}" -w "{url}"\n')


def setup(label):
    cal = next((c for c in CALENDARS if c[0].lower() == label.lower() and not c[2]), None)
    if not cal:
        sys.exit(f"No private calendar called “{label}”. Choose from: "
                 + ", ".join(c[0] for c in CALENDARS if not c[2]))
    label, which = cal[0], cal[1]
    others = {address(c): c[0] for c in CALENDARS if c[0] != label and not c[2]}
    print(f"Connecting your “{label}” Google calendar to the menu bar.\n")
    print("Google Calendar's settings will open in your browser. There:")
    print(f"  1. On the left, under “Settings for my calendars”, click {which}.")
    print("  2. Scroll down to “Integrate calendar”.")
    print("  3. Copy the “Secret address in iCal format” (the copy icon beside it).\n")
    print("That address works like a password: anyone who has it can read this")
    print("calendar. It is stored in your Mac's Keychain and nowhere else.\n")
    input("Press Return to open Google Calendar settings… ")
    subprocess.run(["open", SETTINGS])
    while True:
        url = getpass.getpass("\nPaste the secret address (it stays hidden), then press Return: ").strip()
        if not url:
            sys.exit("Nothing pasted, so nothing changed.")
        if "/public/" in url:
            print("  That is the public address, which only works for public calendars."
                  " Copy the secret one, just below it.")
            continue
        if not (url.startswith("https://calendar.google.com/calendar/ical/") and url.endswith(".ics")):
            print("  That doesn't look like a Google calendar address: it should start with"
                  " https://calendar.google.com/calendar/ical/ and end with .ics")
            continue
        if url in others:
            print(f"  That's the address you already saved for “{others[url]}”. In Google's"
                  f" settings, click {which}, then copy its secret address.")
            continue
        try:
            found = len(expand(download(url), date.today(), DAYS))
        except Exception as err:
            print(f"  Google didn't accept that address ({err}). Try copying it again.")
            continue
        break
    remember(label, url)
    if address(cal) != url:
        sys.exit("Couldn't save it to the Keychain, so nothing changed.")
    load(force=True)
    subprocess.run(["open", "-g", "swiftbar://refreshallplugins"])
    print(f"\nDone: {found} event{'' if found == 1 else 's'} in the next {DAYS} days."
          " The menu bar is updating now; you can close this window.")


CONSOLE = "https://console.cloud.google.com"


def step(n, text, url=None):
    print(f"\n── Step {n} ──\n{text}")
    if url:
        input("\nPress Return to open that page in your browser… ")
        subprocess.run(["open", url])
    input("\nPress Return here once that's done… ")


def find_client_file():
    """The OAuth client file just downloaded from Google, or one the user drags in."""
    downloads = sorted((Path.home() / "Downloads").glob("client_secret_*.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    if downloads and time.time() - downloads[0].stat().st_mtime < 3 * 3600:
        print(f"\nFound the file Google gave you: {downloads[0].name}")
        return downloads[0]
    while True:
        raw = input("\nCouldn't find it in Downloads. Drag the downloaded .json file into this window,"
                    " then press Return: ").strip().strip("'\"").replace("\\ ", " ")
        if not raw:
            sys.exit("Nothing given, so nothing changed.")
        if Path(raw).expanduser().is_file():
            return Path(raw).expanduser()
        print("  That isn't a file I can open. Try dragging it in again.")


def sign_in(client):
    """Google's sign-in for an installed app: the browser comes back to a one-off local page
    with a code, which is swapped for a refresh token. PKCE keeps the code useless to anyone else."""
    import hashlib
    import secrets
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import urlencode, urlparse, parse_qs

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    got = {}

    class Back(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            if q.get("state", [""])[0] != state:
                self.send_response(400)
                self.end_headers()
                return
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            ok = "code" in got
            self.wfile.write((
                "<html><body style='font:16px -apple-system;margin:3em'>"
                + ("<h2>Connected.</h2><p>You can close this tab and go back to Terminal.</p>" if ok else
                   f"<h2>Not connected</h2><p>Google said: {html.escape(got.get('error', 'no reason given'))}</p>")
                + "</body></html>").encode())

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Back)
    server.timeout = 300
    redirect = f"http://127.0.0.1:{server.server_port}"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    subprocess.run(["open", url])
    while not got:
        server.handle_request()
        if not got:
            sys.exit("No answer from Google within 5 minutes, so nothing changed. Run this again to retry.")
    server.server_close()
    if "code" not in got:
        sys.exit(f"Google didn't connect ({got.get('error', 'no reason given')}), so nothing changed.")
    token = post_form(TOKEN_URL, {"client_id": client["client_id"], "client_secret": client["client_secret"],
                                  "code": got["code"], "code_verifier": verifier,
                                  "redirect_uri": redirect, "grant_type": "authorization_code"})
    if "refresh_token" not in token:
        sys.exit("Google connected but gave no lasting sign-in, so nothing changed. Run this again.")
    return {"refresh_token": token["refresh_token"]}


def google_setup():
    print("Showing your Google Calendar colours in the menu bar.\n")
    print("Google only shares event colours through its official Calendar connection, so this")
    print("makes a small private app on your Google account that can READ your calendar, nothing")
    print("else. It's free. Use the Google account your calendar is on.")
    print("Everything it needs is kept in your Mac's Keychain.")

    if keychain_get("google-client") and input(
            "\nGoogle's app is already set up here. Just sign in again? [Y/n] ").strip().lower() in ("", "y", "yes"):
        client = keychain_get("google-client")
        downloaded = None
    else:
        step(1, "Make a project to hold the app. On the page that opens:\n"
                "  • Project name: Menu bar calendar\n"
                "  • Click Create, and wait a few seconds until it's made.",
             f"{CONSOLE}/projectcreate")
        step(2, "Switch on Google's Calendar connection for it. On the page that opens:\n"
                "  • Check the project name at the top says “Menu bar calendar” (switch to it if not).\n"
                "  • Click Enable.",
             f"{CONSOLE}/apis/library/calendar-json.googleapis.com")
        step(3, "Name the app. On the page that opens, click Get started, then:\n"
                "  • App name: Menu bar calendar.  User support email: your address.  Next.\n"
                "  • Audience: External.  Next.\n"
                "  • Contact email: your address.  Next.\n"
                "  • Tick that you agree, then Continue and Create.",
             f"{CONSOLE}/auth/overview")
        step(4, "Let your own account in. On the page that opens, under “Test users”, click\n"
                "Add users, type your Google address, and Save.\n"
                "A new app starts in Testing, where Google ends the sign-in after 7 days and the menu\n"
                "offers “Reconnect Google…”. To make the sign-in last, publish the app afterwards:\n"
                "  • On the Branding page, set the home page to https://demonty3.github.io/menu-bar-calendar/\n"
                "    and the privacy policy to https://demonty3.github.io/menu-bar-calendar/privacy.html,\n"
                "    add the authorised domain demonty3.github.io, and Save.\n"
                "  • Back on this page, click Publish app, then Confirm.\n"
                "  • Then choose “Reconnect Google…” once, so the sign-in is made under the published app.\n"
                "(The app made on 18 Nov 2026 is already published.)",
             f"{CONSOLE}/auth/audience")
        step(5, "Make the key this Mac signs in with. On the page that opens:\n"
                "  • Application type: Desktop app.  Name: Menu bar calendar.  Create.\n"
                "  • In the box that appears, click Download JSON. (Then you can close the box.)",
             f"{CONSOLE}/auth/clients/create")
        downloaded = find_client_file()
        try:
            raw = json.loads(downloaded.read_text())
            raw = raw.get("installed") or raw.get("web") or raw
            client = {"client_id": raw["client_id"], "client_secret": raw["client_secret"]}
        except (OSError, ValueError, KeyError):
            sys.exit("That file isn't the one Google gives for a Desktop app. Run this again from step 5.")
        keychain_put("google-client", client)
        if keychain_get("google-client") != client:
            sys.exit("Couldn't save to the Keychain, so nothing changed.")

    print("\n── Last step ──\nSign in to Google in the browser tab that opens now.")
    print("Google will warn “Google hasn't verified this app”: that's expected, because the app is")
    print("your own. Click Advanced, then “Go to Menu bar calendar (unsafe)”, then Continue.")
    input("\nPress Return to open the sign-in… ")
    keychain_put("google-token", sign_in(client))
    if not google_signed_in():
        sys.exit("Couldn't save to the Keychain, so nothing changed.")

    cache = load(force=True)
    if cache.get("google") != "on":
        sys.exit(f"Signed in, but reading the calendar failed: {cache.get('google_error')}")
    events = [e for c in cache["calendars"].values() for e in c.get("events", [])]
    subprocess.run(["open", "-g", "swiftbar://refreshallplugins"])
    print(f"\nDone: read {len(events)} events with their colours. The menu bar is updating now.")
    if downloaded:
        if input(f"\nThe file {downloaded.name} is now in the Keychain and no longer needed."
                 " Move it to the Bin? [Y/n] ").strip().lower() in ("", "y", "yes"):
            subprocess.run(["/usr/bin/osascript", "-e",
                            f'tell application "Finder" to delete POSIX file "{downloaded}"'],
                           capture_output=True)
            print("Moved to the Bin.")
    print("You can close this window.")


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["--google-setup"]:
        google_setup()
    elif args[:1] == ["--setup"]:
        setup(" ".join(args[1:]).replace("_", " ") or "Main")
    elif args[:1] == ["--refresh"]:
        load(force=True)
    else:
        render(load())
