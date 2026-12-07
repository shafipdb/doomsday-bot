# doomsday-bot

Telegram alert when Avengers: Doomsday tickets go on sale at Star Cineplex.
Send the bot any message (or `/status`) to hear where things stand; `/reset` after a false alarm.

## How it runs: on a spare Android phone

Star Cineplex blocks visits from servers (like GitHub), so the bot runs on an old
Android phone kept on charge and on Wi-Fi:

- **Web Alert** watches https://starcineplex.com/movies/avengers-doomsday
- **MacroDroid** writes Web Alert's notification into `Download/doomsday_status.txt`
- **Termux** runs `bot.py`, which messages you when that file changes and answers "status"

### 1. Web Alert (Play Store)
1. Tap **+**, open `https://starcineplex.com/movies/avengers-doomsday`.
2. Select the **"BOOKINGS OPEN CLOSER TO RELEASE"** text, check every **15 min**, notifications on, save.
3. Tap **check now**: it must show the Doomsday page (not a "security verification" page).

### 2. MacroDroid (Play Store)
1. **Add Macro** → Trigger: **Notification → Notification Received** → app: **Web Alert** (allow notification access).
2. Action: **Files → Write to File** → folder **Download**, file name **doomsday_status.txt**,
   text: `[notification]` (or any text), **overwrite**. Save the macro.

### 3. Termux (install from F-Droid or GitHub, not the Play Store; needs Android 7+)
```
termux-setup-storage            # tap Allow
pkg update && pkg install python git
pip install requests
git clone https://github.com/shafipdb/doomsday-bot
cd doomsday-bot
echo 'export TELEGRAM_BOT_TOKEN=PASTE_YOUR_TOKEN' >> ~/.bashrc
echo 'export TELEGRAM_CHAT_ID=PASTE_YOUR_CHAT_ID' >> ~/.bashrc
source ~/.bashrc
termux-wake-lock
python bot.py
```
The bot says "✅ Doomsday bot is on". Leave Termux open.
Next time: open Termux, `cd doomsday-bot`, `termux-wake-lock`, `python bot.py`.

### 4. Keep it alive
Settings → Apps → **Web Alert**, **MacroDroid**, **Termux** → Battery → **Unrestricted**.
Keep the phone charging and on Wi-Fi. You get a "🌙 Still watching" message every evening at 10 pm.

### 5. Test
Send "status" to the bot → "⏳ Not on sale yet…". In MacroDroid, run the macro once (test) →
the bot sends an alert. Then send `/reset`.

## On a PC instead (only while it's on)
`pip install requests playwright && python -m playwright install chromium`, then run with
`TICKET_SOURCE=browser` — the bot opens the page itself every 5 minutes.
