"""
Star Cineplex -> Telegram bot for Avengers: Doomsday tickets.

What it does
  * Every 5 minutes it opens the movie's page on starcineplex.com in a headless
    browser. Right now that page says "BOOKINGS OPEN CLOSER TO RELEASE".
    Tickets are on sale once showtimes (links to /shows/.../seats) appear
    there for any date, or that notice disappears.
  * It messages you ONLY when tickets go on sale (once).
  * Send the bot any message ("status", "what's the situation?") and it checks
    the site right then and tells you where things stand.
  * AI images & videos (see ai_studio.py): /image, /video, photo edits,
    /animate, /removebg, /upscale, /models, /ratio, /balance, /help.

Settings (environment variables)
  TELEGRAM_BOT_TOKEN   from @BotFather                      (required)
  TELEGRAM_CHAT_ID     your own chat id, from @userinfobot  (required)
  MOVIE_KEYWORD        default "doomsday"
  MOVIE_URL            default https://starcineplex.com/movies/avengers-doomsday
  CHECK_EVERY_MIN      default 5
  MAX_RUNTIME_MIN      0 = run forever (own computer / server);
                       GitHub Actions sets 28 so each run ends before the next
  MUAPI_API_KEY        from muapi.ai, for the AI features (optional)
  TICKET_CHECKS        "on" (default) or "off". Off = AI bot only: no Star Cineplex
                       checks, and any normal message makes an image
  AI_DRAIN_MIN         default 20: at the end of a run, wait up to this long for
                       AI generations that are still running
"""

import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

import requests
import ai_studio

sys.stdout.reconfigure(line_buffering=True)   # show logs live on GitHub

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()
MOVIE = os.environ.get("MOVIE_KEYWORD", "doomsday").strip().lower()
BASE = os.environ.get("SITE", "https://starcineplex.com").rstrip("/")
MOVIE_URL = os.environ.get("MOVIE_URL", BASE + "/movies/avengers-doomsday")
CHECK_EVERY = int(os.environ.get("CHECK_EVERY_MIN", "5")) * 60
MAX_RUNTIME = int(os.environ.get("MAX_RUNTIME_MIN", "0")) * 60
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
API = f"https://api.telegram.org/bot{TOKEN}"
DHAKA = timezone(timedelta(hours=6))
ERROR_ALERT_AFTER = 24  # failed checks in a row (~2 h at 5-min checks) before warning you
NOT_YET = "bookings open closer to release"
AI_DRAIN = int(os.environ.get("AI_DRAIN_MIN", "20")) * 60
TICKETS = os.environ.get("TICKET_CHECKS", "on").strip().lower() not in ("off", "0", "false", "no")
ai_studio.init(TOKEN, tickets=TICKETS)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

SHOW_LINKS_JS = """() => Array.from(document.querySelectorAll('a[href*="/shows/"]')).map(a => a.href)"""
MOVIE_LINKS_JS = """(m) => Array.from(document.querySelectorAll('a[href*="/movies/"]'))
  .filter(a => (a.innerText + ' ' + a.getAttribute('href')).toLowerCase().includes(m))
  .map(a => a.href)"""
DATE_RE = re.compile(r"\b\d{1,2}\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b", re.I)


class SiteUnreadable(Exception):
    pass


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
        "offset": offset, "timeout": wait,
        "allowed_updates": '["message", "callback_query"]'})
    r.raise_for_status()
    return r.json().get("result", [])


# ---------------------------------------------------------- site check ----

def _load(page, url):
    resp = page.goto(url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    text = page.inner_text("body")
    status = resp.status if resp else None
    print(f"[load] {url} -> {page.url} status={status} title={page.title()!r} "
          f"chars={len(text)} start={text[:150]!r}")
    return status, text


def _find_show_links(page):
    """Show links on the page, also after clicking each date tab."""
    links = set(page.evaluate(SHOW_LINKS_JS))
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
            page.wait_for_timeout(1500)
            found = page.evaluate(SHOW_LINKS_JS)
            if found:
                print(f"[shows] found under date tab {label!r}")
                links.update(found)
                break
        except Exception:
            continue
    return links


def check_site():
    """level 0 = not on the site, 1 = listed, bookings not open,
    2 = tickets on sale. Raises SiteUnreadable if the site didn't load right."""
    from playwright.sync_api import sync_playwright   # only needed for ticket checks
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(user_agent=UA, locale="en-US")
            url = MOVIE_URL
            status, text = _load(page, url)
            if status == 404 or MOVIE not in text.lower():
                # Page moved? Look for the movie in the listings.
                found, site_ok = None, False
                for lst in (BASE + "/movies?status=coming-soon",
                            BASE + "/movies?status=now-showing", BASE + "/"):
                    st, t = _load(page, lst)
                    if st == 200 and "cineplex" in (t + page.title()).lower():
                        site_ok = True
                    links = page.evaluate(MOVIE_LINKS_JS, MOVIE)
                    if links:
                        found = links[0]
                        break
                if not found:
                    if not site_ok:
                        raise SiteUnreadable("Star Cineplex pages did not load properly")
                    return {"level": 0, "url": BASE, "sure": True}
                url = found
                status, text = _load(page, url)
                if MOVIE not in text.lower():
                    raise SiteUnreadable("movie page did not load properly")
            not_yet = NOT_YET in text.lower()
            shows = _find_show_links(page)
            print(f"[result] not_yet_notice={not_yet} show_links={len(shows)}")
            if shows:
                return {"level": 2, "url": url, "sure": True}
            if not_yet:
                return {"level": 1, "url": url, "sure": True}
            return {"level": 2, "url": url, "sure": False}
        finally:
            browser.close()


def now_text():
    return datetime.now(DHAKA).strftime("%d %b, %I:%M %p")


def status_text(res):
    if res is None:
        return ("⚠️ I couldn't read the Star Cineplex website just now, so I can't "
                f"tell. Try again in a few minutes, or check {MOVIE_URL}")
    if res["level"] == 2 and res["sure"]:
        return (f"🎟️ ON SALE! Showtimes for Avengers: Doomsday are up on Star Cineplex "
                f"({now_text()}).\n{res['url']}")
    if res["level"] == 2:
        return ("🎟️ Booking looks OPEN for Avengers: Doomsday — the \"Bookings open closer "
                f"to release\" notice is gone ({now_text()}). Check now:\n{res['url']}")
    if res["level"] == 1:
        return (f"⏳ Not on sale yet ({now_text()}). Star Cineplex lists Avengers: Doomsday "
                "as Coming Soon and says \"Bookings open closer to release\". "
                "I'll message you the moment booking opens.")
    return (f"❌ Not on sale yet ({now_text()}). Avengers: Doomsday isn't on the Star "
            "Cineplex website at the moment. I'll message you the moment tickets open.")


def safe_check():
    try:
        return check_site()
    except Exception:
        traceback.print_exc()
        return None


# ----------------------------------------------------------- main loop ----

def scheduled_check(state):
    res = safe_check()
    if res is None:
        state["errors"] = state.get("errors", 0) + 1
        if state["errors"] == ERROR_ALERT_AFTER:
            send("⚠️ I haven't been able to read the Star Cineplex website for about "
                 "2 hours. I'll keep trying — you may want to check it yourself.")
        return
    state["errors"] = 0
    print(now_text(), "level", res["level"], res["url"])
    if res["level"] == 2 and not state.get("notified"):
        send("🚨 " + status_text(res) + "\n\nBook now before seats go!")
        state["notified"] = True


def handle_message(msg, state):
    chat_id = str(msg["chat"]["id"])
    if chat_id != CHAT_ID:
        send("Sorry, this is a private bot.", chat_id)
        return
    try:
        if ai_studio.handle_message(msg, state):   # photos and AI commands
            return
    except Exception:
        traceback.print_exc()
        send("❌ The AI command failed. Check the GitHub log.")
        return
    if not TICKETS:
        text = (msg.get("text") or "").strip()
        if text and not text.startswith("/"):
            ai_studio.start_job(state, msg["chat"]["id"], msg.get("message_id"), "image", text)
        else:
            send(ai_studio.help_text())
        return
    send("🔎 Checking Star Cineplex now…")
    res = safe_check()
    send(status_text(res))
    if res and res["level"] == 2:
        state["notified"] = True   # you already know; no duplicate alert


def main():
    state = load_state()
    start = time.time()
    if TICKETS and not state.get("started"):
        send("✅ Doomsday ticket bot is on. I'll check Star Cineplex every "
             f"{CHECK_EVERY // 60} minutes and message you only when tickets go on "
             "sale. Send me any message (like \"status\") to get a live check.")
        state["started"] = True
        save_state(state)
    if not state.get("ai_announced"):
        send("🎨 Doomsday bot now makes AI images and videos. Send /help to see how.")
        state["ai_announced"] = True
        save_state(state)

    next_check = time.time() if TICKETS else float("inf")
    while True:
        now = time.time()
        if MAX_RUNTIME and now - start >= MAX_RUNTIME:
            break
        if now >= next_check:
            scheduled_check(state)
            save_state(state)
            next_check = time.time() + CHECK_EVERY
            now = time.time()
        wait = min(50, next_check - now)
        if MAX_RUNTIME:
            wait = min(wait, start + MAX_RUNTIME - now)
        wait = max(1, int(wait))
        try:
            updates = get_updates(state.get("offset"), wait)
        except Exception:
            traceback.print_exc()
            time.sleep(10)
            continue
        for u in updates:
            state["offset"] = u["update_id"] + 1
            save_state(state)          # never answer the same message twice
            if "message" in u:
                handle_message(u["message"], state)
                save_state(state)
            elif "callback_query" in u:
                cq = u["callback_query"]
                cq_chat = str(((cq.get("message") or {}).get("chat") or {}).get("id"))
                if cq_chat == CHAT_ID:
                    try:
                        ai_studio.handle_callback(cq, state)
                    except Exception:
                        traceback.print_exc()
                    save_state(state)
    save_state(state)
    if ai_studio.running_jobs():
        print(f"[ai] waiting for {ai_studio.running_jobs()} AI job(s) to finish…")
        ai_studio.wait_for_jobs(AI_DRAIN)


if __name__ == "__main__":
    main()
