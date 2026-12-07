"""
Doomsday bot: tells you on Telegram when Avengers: Doomsday tickets go on sale
at Star Cineplex, and answers "status" whenever you ask.

Two ways to run it (TICKET_SOURCE):

  webalert  (default; for a spare Android phone)
      The Web Alert app on the phone watches
      https://starcineplex.com/movies/avengers-doomsday . When the page changes,
      MacroDroid writes Web Alert's notification into a small text file
      (STATUS_FILE). This bot, running in Termux on the same phone, sees the file
      change and messages you. Send it "status" any time to hear what Web Alert
      has seen so far. It also sends a short check-in every evening so you know
      the phone is still on.

  browser   (for a PC that is switched on)
      The bot itself opens the page in a headless browser every few minutes and
      also does a live check when you send "status".
      Needs: pip install playwright && python -m playwright install chromium

Settings (environment variables)
  TELEGRAM_BOT_TOKEN   from @BotFather                      (required)
  TELEGRAM_CHAT_ID     your own chat id, from @userinfobot  (required)
  TICKET_SOURCE        "webalert" (default) or "browser"
  STATUS_FILE          webalert mode: file MacroDroid writes, default
                       /storage/emulated/0/Download/doomsday_status.txt
  CHECKIN_HOUR         webalert mode: daily "still watching" message, Dhaka time,
                       default 22 (10 pm); set to "off" to disable
  MOVIE_URL            default https://starcineplex.com/movies/avengers-doomsday
  CHECK_EVERY_MIN      browser mode: default 5
  MAX_RUNTIME_MIN      0 = run forever (default)

Commands: any message or /status = where things stand, /reset = forget a false
alarm (webalert mode), /help.
"""

import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

import requests

sys.stdout.reconfigure(line_buffering=True)

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()
SOURCE = os.environ.get("TICKET_SOURCE", "webalert").strip().lower()
STATUS_FILE = os.environ.get("STATUS_FILE", "/storage/emulated/0/Download/doomsday_status.txt")
CHECKIN = os.environ.get("CHECKIN_HOUR", "22").strip().lower()
MOVIE = os.environ.get("MOVIE_KEYWORD", "doomsday").strip().lower()
BASE = os.environ.get("SITE", "https://starcineplex.com").rstrip("/")
MOVIE_URL = os.environ.get("MOVIE_URL", BASE + "/movies/avengers-doomsday")
CHECK_EVERY = int(os.environ.get("CHECK_EVERY_MIN", "5")) * 60
MAX_RUNTIME = int(os.environ.get("MAX_RUNTIME_MIN", "0")) * 60
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
API = f"https://api.telegram.org/bot{TOKEN}"
DHAKA = timezone(timedelta(hours=6))
FILE_POLL = 20          # seconds between looks at STATUS_FILE
ERROR_ALERT_AFTER = 24  # browser mode: failed checks in a row before warning you
NOT_YET = "bookings open closer to release"
HELP = ("🤖 Doomsday bot\n\n"
        "I'll message you when Avengers: Doomsday tickets look to be on sale at Star Cineplex.\n"
        "• Send any message (or /status) to hear where things stand.\n"
        "• /reset — forget a false alarm and keep watching.")


def now_text(ts=None):
    dt = datetime.fromtimestamp(ts, DHAKA) if ts else datetime.now(DHAKA)
    return dt.strftime("%d %b, %I:%M %p")


# ---------------------------------------------------------------- state ----

def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


# ------------------------------------------------------------- telegram ----

def send(text, chat_id=CHAT_ID):
    try:
        requests.post(f"{API}/sendMessage", timeout=30, data={
            "chat_id": chat_id, "text": text, "disable_web_page_preview": "true"})
    except requests.RequestException:
        traceback.print_exc()


def get_updates(offset, wait):
    r = requests.get(f"{API}/getUpdates", timeout=wait + 15, params={
        "offset": offset, "timeout": wait, "allowed_updates": '["message"]'})
    r.raise_for_status()
    return r.json().get("result", [])


# ------------------------------------------------- webalert (phone) mode ----

def read_status_file():
    """(modified time, text) of the file MacroDroid writes, or (None, "")."""
    try:
        mtime = os.path.getmtime(STATUS_FILE)
        with open(STATUS_FILE, encoding="utf-8", errors="replace") as f:
            return mtime, f.read().strip()[:300]
    except OSError:
        return None, ""


def file_changed(state):
    """True when MacroDroid has written the file since we last accepted it."""
    mtime, _ = read_status_file()
    return mtime is not None and mtime > state.get("baseline_mtime", 0)


def webalert_status(state):
    mtime, text = read_status_file()
    if file_changed(state):
        said = f"\nWeb Alert said: “{text}”" if text else ""
        return (f"🎟️ Web Alert saw the Doomsday page CHANGE at {now_text(mtime)} — "
                f"booking may be open! Check now:\n{MOVIE_URL}{said}\n\n"
                "(If it was a false alarm, send /reset.)")
    since = now_text(state.get("watch_since"))
    if not os.path.exists(os.path.dirname(STATUS_FILE) or "."):
        return "⚠️ I can't reach the phone's Download folder. Run termux-setup-storage."
    return (f"⏳ Not on sale yet. Web Alert hasn't seen any change on the Doomsday page "
            f"since {since}. It still says \"Bookings open closer to release\" as far as "
            f"I know. I'll message you the moment it changes.\n{MOVIE_URL}")


def webalert_tick(state):
    if file_changed(state) and not state.get("alerted"):
        send("🚨 " + webalert_status(state))
        state["alerted"] = True
    if CHECKIN != "off" and not state.get("alerted"):
        now = datetime.now(DHAKA)
        today = now.strftime("%Y-%m-%d")
        if now.hour >= int(CHECKIN) and state.get("checkin_day") != today:
            send(f"🌙 Still watching (phone is on). No change on the Doomsday page yet.")
            state["checkin_day"] = today


def webalert_reset(state):
    mtime, _ = read_status_file()
    state["baseline_mtime"] = mtime or 0
    state["alerted"] = False
    state["watch_since"] = time.time()


# ------------------------------------------------------ browser (PC) mode ----

SHOW_LINKS_JS = """() => Array.from(document.querySelectorAll('a[href*="/shows/"]')).map(a => a.href)"""
MOVIE_SHOWS_JS = """(m) => Array.from(document.querySelectorAll('a[href*="/shows/"]')).filter(a => {
  let box = a.closest('li');
  if (!box || box.querySelectorAll('h3').length !== 1) {
    box = a.parentElement;
    while (box && box.querySelectorAll('h3').length === 0) box = box.parentElement;
    if (!box || box.querySelectorAll('h3').length !== 1) return false;
  }
  const h = box.querySelector('h3');
  const link = h.querySelector('a[href]');
  return (h.innerText + ' ' + (link ? link.getAttribute('href') : '')).toLowerCase().includes(m);
}).map(a => a.href)"""
DATE_RE = re.compile(r"\b\d{1,2}\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b", re.I)


def _load(page, url):
    resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    text = page.inner_text("body")
    status = resp.status if resp else None
    print(f"[load] {url} status={status} title={page.title()!r} chars={len(text)}")
    return status, text


def _find_links(page, js, arg=None):
    run = (lambda: page.evaluate(js, arg)) if arg is not None else (lambda: page.evaluate(js))
    links = set(run())
    if links:
        return links
    buttons = page.locator("button")
    for i in range(min(buttons.count(), 60)):
        b = buttons.nth(i)
        try:
            label = b.inner_text(timeout=1000)
            if not DATE_RE.search(label):
                continue
            b.click(timeout=3000)
            page.wait_for_timeout(2000)
            found = run()
            if found:
                links.update(found)
                break
        except Exception:
            continue
    return links


def browser_check():
    """level 1 = not on sale yet, 2 = on sale. Raises if the site didn't load."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(locale="en-US")
            status, text = _load(page, MOVIE_URL)
            if status != 200 or MOVIE not in text.lower():
                raise RuntimeError(f"movie page did not load properly (status {status})")
            not_yet = NOT_YET in text.lower()
            if _find_links(page, SHOW_LINKS_JS):
                return {"level": 2, "url": MOVIE_URL, "sure": True}
            st, _ = _load(page, BASE + "/showtimes")
            if st == 200 and _find_links(page, MOVIE_SHOWS_JS, MOVIE):
                return {"level": 2, "url": BASE + "/showtimes", "sure": True}
            if not_yet:
                return {"level": 1, "url": MOVIE_URL, "sure": True}
            return {"level": 2, "url": MOVIE_URL, "sure": False}
        finally:
            browser.close()


def browser_status(res):
    if res is None:
        return ("⚠️ I couldn't read the Star Cineplex website just now. Try again in a few "
                f"minutes, or check {MOVIE_URL}")
    if res["level"] == 2 and res["sure"]:
        return f"🎟️ ON SALE! Showtimes for Avengers: Doomsday are up ({now_text()}).\n{res['url']}"
    if res["level"] == 2:
        return ("🎟️ Booking looks OPEN — the \"Bookings open closer to release\" notice is gone "
                f"({now_text()}). Check now:\n{res['url']}")
    return (f"⏳ Not on sale yet ({now_text()}). The page still says \"Bookings open closer "
            "to release\". I'll message you the moment booking opens.")


def safe_browser_check():
    try:
        return browser_check()
    except Exception:
        traceback.print_exc()
        return None


def browser_tick(state):
    res = safe_browser_check()
    if res is None:
        state["errors"] = state.get("errors", 0) + 1
        if state["errors"] == ERROR_ALERT_AFTER:
            send("⚠️ I haven't been able to read the Star Cineplex website for about 2 hours.")
        return
    state["errors"] = 0
    if res["level"] == 2 and not state.get("alerted"):
        send("🚨 " + browser_status(res) + "\n\nBook now before seats go!")
        state["alerted"] = True


# ----------------------------------------------------------- main loop ----

def handle_message(msg, state):
    chat_id = str(msg["chat"]["id"])
    if chat_id != CHAT_ID:
        send("Sorry, this is a private bot.", chat_id)
        return
    text = (msg.get("text") or "").strip().lower()
    if text in ("/help", "/start"):
        send(HELP)
    elif text == "/reset":
        if SOURCE == "webalert":
            webalert_reset(state)
        state["alerted"] = False
        send("👍 Reset. I'm watching for the next change.")
    elif SOURCE == "webalert":
        send(webalert_status(state))
    else:
        send("🔎 Checking Star Cineplex now…")
        res = safe_browser_check()
        send(browser_status(res))
        if res and res["level"] == 2:
            state["alerted"] = True


def main():
    state = load_state()
    start = time.time()
    if state.get("mode") != SOURCE:          # first run in this mode
        state = {"offset": state.get("offset"), "mode": SOURCE}
        if SOURCE == "webalert":
            webalert_reset(state)            # ignore anything already in the file
        save_state(state)
        how = ("Web Alert on this phone" if SOURCE == "webalert"
               else f"checks every {CHECK_EVERY // 60} minutes")
        send(f"✅ Doomsday bot is on ({how}). I'll message you only when tickets look "
             "to be on sale. Send any message to get the current status.")

    tick_every = FILE_POLL if SOURCE == "webalert" else CHECK_EVERY
    next_tick = time.time()
    while True:
        now = time.time()
        if MAX_RUNTIME and now - start >= MAX_RUNTIME:
            break
        if now >= next_tick:
            try:
                webalert_tick(state) if SOURCE == "webalert" else browser_tick(state)
            except Exception:
                traceback.print_exc()
            save_state(state)
            next_tick = time.time() + tick_every
            now = time.time()
        wait = max(1, int(min(50, next_tick - now)))
        try:
            updates = get_updates(state.get("offset"), wait)
        except Exception:
            traceback.print_exc()
            time.sleep(10)
            continue
        for u in updates:
            state["offset"] = u["update_id"] + 1
            save_state(state)                # never answer the same message twice
            if "message" in u:
                handle_message(u["message"], state)
                save_state(state)
    save_state(state)


if __name__ == "__main__":
    main()
