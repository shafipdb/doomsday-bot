"""
Star Cineplex -> Telegram bot for Avengers: Doomsday tickets.

What it does
  * Every 5 minutes it opens the Star Cineplex website in a headless browser
    and looks for Doomsday with a Buy/Book ticket button.
  * It messages you ONLY when tickets go on sale (once).
  * Send the bot any message ("status", "what's the situation?", /status ...)
    and it checks the site right then and tells you where things stand,
    e.g. "Not on sale yet - listed as Coming Soon" or "ON SALE".

Settings (environment variables)
  TELEGRAM_BOT_TOKEN   from @BotFather                      (required)
  TELEGRAM_CHAT_ID     your own chat id, from @userinfobot  (required)
  MOVIE_KEYWORD        default "doomsday"
  PAGES                comma-separated pages to scan, default the home page
  CHECK_EVERY_MIN      default 5
  MAX_RUNTIME_MIN      0 = run forever (own computer / server);
                       GitHub Actions sets 28 so each run ends before the next
"""

import json
import os
import time
import traceback
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import requests
from playwright.sync_api import sync_playwright

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"].strip()
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"].strip()
MOVIE = os.environ.get("MOVIE_KEYWORD", "doomsday").strip().lower()
PAGES = [p.strip() for p in os.environ.get("PAGES", "https://www.cineplexbd.com/").split(",") if p.strip()]
CHECK_EVERY = int(os.environ.get("CHECK_EVERY_MIN", "5")) * 60
MAX_RUNTIME = int(os.environ.get("MAX_RUNTIME_MIN", "0")) * 60
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
API = f"https://api.telegram.org/bot{TOKEN}"
DHAKA = timezone(timedelta(hours=6))
ERROR_ALERT_AFTER = 24  # failed checks in a row (~2 h at 5-min checks) before warning you

SALE_WORDS = [
    "buy ticket", "buy tickets", "buy now", "book now", "book ticket",
    "book tickets", "purchase", "get ticket", "get tickets", "select seat",
]

# Finds elements that mention the movie, then looks at the surrounding movie
# "card" (a few parent levels, kept small so another film's button is not
# counted) for a buy/book ticket button and a link to the movie's page.
FIND_JS = """
(args) => {
  const [movie, saleWords] = args;
  const hits = [];
  for (const el of document.querySelectorAll('body *')) {
    const own = Array.from(el.childNodes)
      .filter(n => n.nodeType === 3).map(n => n.textContent).join(' ').toLowerCase();
    const attr = ((el.getAttribute('alt') || '') + ' ' + (el.getAttribute('title') || '')).toLowerCase();
    if (!own.includes(movie) && !attr.includes(movie)) continue;
    let box = el, onSale = false, link = null, soon = false;
    for (let i = 0; i < 6 && box; i++) {
      const t = (box.innerText || '').toLowerCase();
      // Stop once the box has grown past one movie card.
      if (t.length > 700) break;
      if (box.querySelectorAll('h1,h2,h3,h4,h5,h6').length > 1) break;
      if (box.querySelectorAll('img').length > 3) break;
      const buttons = Array.from(box.querySelectorAll('a,button,[role=button],input[type=submit]'))
        .filter(b => saleWords.some(w => ((b.innerText || b.value || '') + '').toLowerCase().includes(w)));
      if (buttons.length > 1) break;
      if (buttons.length === 1) onSale = true;
      if (t.includes('coming soon') || t.includes('upcoming')) soon = true;
      if (!link) {
        const a = box.closest('a[href]') || box.querySelector('a[href]');
        if (a) link = a.href;
      }
      // A box with a poster that has look-alike siblings (same tag and class,
      // also with a poster) is one card in a list of movies: stop here.
      const hasImg = b => b.tagName === 'IMG' || b.querySelector('img');
      const parent = box.parentElement;
      if (parent && hasImg(box) && Array.from(parent.children).some(c =>
            c !== box && c.tagName === box.tagName && c.className === box.className && hasImg(c))) break;
      box = parent;
    }
    hits.push({ onSale, soon, link });
  }
  return hits;
}
"""

BUTTON_JS = """
(saleWords) => Array.from(document.querySelectorAll('a,button,[role=button],input[type=submit]'))
  .some(b => !b.closest('header,nav,footer') && b.offsetParent !== null &&
    saleWords.some(w => ((b.innerText || b.value || '') + '').toLowerCase().includes(w)))
"""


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


# ---------------------------------------------------------- site check ----

def check_site():
    """Returns dict: level 0 = not on the site, 1 = listed but no ticket
    button, 2 = tickets look on sale; plus url and a coming-soon hint."""
    level, url, soon = 0, None, False
    host = urlparse(PAGES[0]).netloc.replace("www.", "")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"))
            detail_links = []
            for pg in PAGES:
                page.goto(pg, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(6000)          # let the movie list load
                for _ in range(4):                    # trigger lazy-loaded cards
                    page.mouse.wheel(0, 2500)
                    page.wait_for_timeout(800)
                hits = page.evaluate(FIND_JS, [MOVIE, SALE_WORDS])
                if not hits and MOVIE in page.inner_text("body").lower():
                    hits = [{"onSale": False, "soon": False, "link": None}]
                for h in hits:
                    level = max(level, 2 if h["onSale"] else 1)
                    soon = soon or h["soon"]
                    url = url or h["link"] or pg
                    link = h["link"]
                    if link and host in urlparse(link).netloc and link not in detail_links:
                        detail_links.append(link)
            # Listed but no button on the list? Look on the movie's own page.
            if level == 1:
                for link in detail_links[:3]:
                    try:
                        page.goto(link, wait_until="domcontentloaded", timeout=60000)
                        page.wait_for_timeout(5000)
                        text = page.inner_text("body").lower()
                        # a real ticket button, not a "Buy Ticket" menu link
                        has_button = page.evaluate(BUTTON_JS, SALE_WORDS)
                        if MOVIE in text and has_button:
                            level, url = 2, link
                            break
                    except Exception:
                        pass
        finally:
            browser.close()
    return {"level": level, "url": url, "soon": soon}


def now_text():
    return datetime.now(DHAKA).strftime("%d %b, %I:%M %p")


def status_text(res):
    if res is None:
        return ("⚠️ I couldn't load the Star Cineplex website just now, so I can't "
                "tell. Try again in a few minutes, or check https://www.cineplexbd.com/")
    if res["level"] == 2:
        return (f"🎟️ ON SALE! Avengers: Doomsday tickets look to be on sale at Star "
                f"Cineplex ({now_text()}).\n{res['url'] or PAGES[0]}")
    if res["level"] == 1:
        where = "listed as Coming Soon" if res["soon"] else "listed on the site"
        return (f"⏳ Not on sale yet ({now_text()}). Avengers: Doomsday is {where}, "
                "but there's no Buy Ticket button. I'll message you the moment there is.")
    return (f"❌ Not on sale yet ({now_text()}). Avengers: Doomsday isn't on the Star "
            "Cineplex website at all yet. I'll message you the moment tickets open.")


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
            send("⚠️ I haven't been able to load the Star Cineplex website for about "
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
    send("🔎 Checking Star Cineplex now…")
    res = safe_check()
    send(status_text(res))
    if res and res["level"] == 2:
        state["notified"] = True   # you already know; no duplicate alert


def main():
    state = load_state()
    start = time.time()
    if not state.get("started"):
        send("✅ Doomsday ticket bot is on. I'll check Star Cineplex every "
             f"{CHECK_EVERY // 60} minutes and message you only when tickets go on "
             "sale. Send me any message (like \"status\") to get a live check.")
        state["started"] = True
        save_state(state)

    next_check = time.time()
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
    save_state(state)


if __name__ == "__main__":
    main()
