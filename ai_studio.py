"""
AI image & video generation for Doomsday bot, using the Muapi.ai API
(the same cloud API the Open-Generative-AI app uses).

Commands (only your own chat can use them):
  /image <prompt>            make an image          (alias: /imagine)
  /video <prompt>            make a video
  photo + caption            edit the photo using the caption
  photo, no caption          buttons: Animate / Remove BG / Upscale
  /animate <prompt>          photo -> video (as a photo caption, or reply to a photo)
  /removebg, /upscale        (as a photo caption, or reply to a photo)
  /models  /ratio            choose models and aspect ratio
  /aisettings                show current choices
  /balance                   Muapi credit balance
  /help                      this list

Generations run in background threads, so the ticket checks keep running.

Settings (environment variables / GitHub secrets):
  MUAPI_API_KEY   from muapi.ai (paid credits): videos, edits, other models
  CF_ACCOUNT_ID   Cloudflare account ID   } optional: FREE images with
  CF_API_TOKEN    Cloudflare API token    } FLUX.1 Schnell (Workers AI)
"""

import base64
import json
import os
import threading
import time
import traceback

import requests

MUAPI_KEY = os.environ.get("MUAPI_API_KEY", "").strip()
CF_ACCOUNT = os.environ.get("CF_ACCOUNT_ID", "").strip()
CF_TOKEN = os.environ.get("CF_API_TOKEN", "").strip()
CF_READY = bool(CF_ACCOUNT and CF_TOKEN)
MUAPI = "https://api.muapi.ai/api/v1"
MAX_JOBS = 3                              # generations running at the same time
TG_UPLOAD_LIMIT = 49 * 1024 * 1024        # bots can send files up to 50 MB
TIMEOUTS = {"image": 300, "edit": 300, "tools": 300, "video": 1500, "animate": 1500}

# Ids, endpoints and inputs come from the Open-Generative-AI model catalog.
#   size "ratio": sends aspect_ratio (must be in `ratios`)
#   size "wh":    sends width/height worked out from the chosen ratio
MODELS = {
    "image": {
        "cf-flux-schnell": {
            "name": "FLUX.1 Schnell (FREE, square)", "provider": "cloudflare",
            "cf_model": "@cf/black-forest-labs/flux-1-schnell", "size": "none",
            "extra": {"steps": 4}},
        "nano-banana-2": {
            "name": "Nano Banana 2", "endpoint": "nano-banana-2", "size": "ratio",
            "ratios": ["1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"],
            "extra": {"resolution": "1k", "output_format": "jpg"}},
        "flux-schnell": {
            "name": "FLUX.1 Schnell (cheap, fast)", "endpoint": "flux-schnell-image", "size": "wh",
            "wh_step": 64, "wh_max": 2048, "extra": {"num_images": 1}},
        "flux-dev": {
            "name": "FLUX.1 Dev", "endpoint": "flux-dev-image", "size": "wh",
            "wh_step": 64, "wh_max": 2048, "extra": {"num_images": 1}},
        "seedream-4.5": {
            "name": "Seedream 4.5", "endpoint": "bytedance-seedream-v4.5", "size": "ratio",
            "ratios": ["1:1", "16:9", "9:16", "4:3", "3:4", "2:3", "3:2", "21:9"],
            "extra": {"quality": "basic"}},
        "gpt-image-1.5": {
            "name": "GPT Image 1.5", "endpoint": "gpt-image-1.5", "size": "ratio",
            "ratios": ["1:1", "2:3", "3:2"], "extra": {"quality": "medium"}},
        "midjourney-v7": {
            "name": "Midjourney V7", "endpoint": "midjourney-v7", "size": "ratio",
            "ratios": ["1:1", "16:9", "9:16", "3:4", "4:3", "21:9"]},
        "z-image-turbo": {
            "name": "Z-Image Turbo", "endpoint": "z-image-turbo", "size": "wh",
            "wh_step": 16, "wh_max": 1536},
    },
    "edit": {
        "nano-banana-2-edit": {
            "name": "Nano Banana 2 Edit", "endpoint": "nano-banana-2-edit", "size": "ratio",
            "image_field": "images_list", "default_ratio": "auto",
            "ratios": ["auto", "1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"],
            "extra": {"resolution": "1k", "output_format": "jpg"}},
        "flux-kontext-pro": {
            "name": "Flux Kontext Pro", "endpoint": "flux-kontext-pro-i2i", "size": "ratio",
            "image_field": "images_list", "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]},
        "seedream-4.5-edit": {
            "name": "Seedream 4.5 Edit", "endpoint": "bytedance-seedream-v4.5-edit", "size": "ratio",
            "image_field": "images_list",
            "ratios": ["1:1", "16:9", "9:16", "4:3", "3:4", "2:3", "3:2", "21:9"],
            "extra": {"quality": "basic"}},
    },
    "video": {
        "seedance-pro-fast": {
            "name": "Seedance 1.0 Pro Fast", "endpoint": "seedance-pro-t2v-fast", "size": "ratio",
            "ratios": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"],
            "extra": {"duration": 5, "resolution": "480p"}},
        "kling-2.5-turbo": {
            "name": "Kling 2.5 Turbo Pro", "endpoint": "kling-v2.5-turbo-pro-t2v", "size": "ratio",
            "ratios": ["16:9", "9:16", "1:1"], "extra": {"duration": 5}},
        "wan-2.5-fast": {
            "name": "Wan 2.5 Fast", "endpoint": "wan2.5-text-to-video-fast", "size": "ratio",
            "ratios": ["16:9", "9:16"], "extra": {"duration": 5, "resolution": "720p"}},
        "hailuo-02": {
            "name": "Hailuo 02 Standard", "endpoint": "minimax-hailuo-02-standard-t2v", "size": "none",
            "extra": {"duration": 6, "resolution": "768P"}},
        "veo-3.1-fast": {
            "name": "Veo 3.1 Fast (pricey, has sound)", "endpoint": "veo3.1-fast-text-to-video",
            "size": "ratio", "ratios": ["16:9", "9:16"], "extra": {"duration": 8, "resolution": "720p"}},
    },
    "animate": {
        "seedance-pro-fast-i2v": {
            "name": "Seedance Pro Fast", "endpoint": "seedance-pro-i2v-fast", "size": "none",
            "image_field": "image_url", "extra": {"duration": 5, "resolution": "480p"}},
        "kling-2.5-turbo-i2v": {
            "name": "Kling 2.5 Turbo Pro", "endpoint": "kling-v2.5-turbo-pro-i2v", "size": "none",
            "image_field": "image_url", "extra": {"duration": 5}},
        "wan-2.5-fast-i2v": {
            "name": "Wan 2.5 Fast", "endpoint": "wan2.5-image-to-video-fast", "size": "none",
            "image_field": "image_url", "extra": {"duration": 5, "resolution": "720p"}},
        "hailuo-02-i2v": {
            "name": "Hailuo 02 Standard", "endpoint": "minimax-hailuo-02-standard-i2v", "size": "none",
            "image_field": "image_url", "extra": {"duration": 6, "resolution": "768P"}},
    },
    "tools": {
        "removebg": {"name": "Background remover", "endpoint": "ai-background-remover",
                     "size": "none", "image_field": "image_url", "no_prompt": True},
        "upscale": {"name": "Upscaler", "endpoint": "ai-image-upscale",
                    "size": "none", "image_field": "image_url", "no_prompt": True},
    },
}
LABELS = {"image": "🖼 Image", "edit": "✏️ Photo edit", "video": "🎬 Video", "animate": "🎞 Photo→video"}
RATIOS = ["1:1", "9:16", "16:9", "4:5", "3:4", "4:3", "2:3", "3:2", "21:9"]
DEFAULTS = {"image": "cf-flux-schnell" if CF_READY else "nano-banana-2", "edit": "nano-banana-2-edit", "video": "seedance-pro-fast",
            "animate": "seedance-pro-fast-i2v", "ratio": "1:1"}

TICKETS_ENABLED = True

HELP_TICKETS = "🎟️ Tickets: send any normal message (like \"status\") for a live Star Cineplex check.\n\n"
HELP_NO_TICKETS = ("✍️ Just send any text and I'll make an image of it"
                   + (" (free)." if CF_READY else ".") + "\n\n")
HELP = (
    "🎨 AI images & videos:\n"
    "/image <prompt> – make an image\n"
    "/video <prompt> – make a video\n"
    "Photo + caption – edit the photo\n"
    "Photo, no caption – Animate / Remove BG / Upscale buttons\n"
    "/animate <prompt> – photo → video (as caption, or reply to a photo)\n"
    "/removebg, /upscale – as caption, or reply to a photo\n"
    "/models – choose models\n"
    "/ratio – aspect ratio\n"
    "/aisettings – current choices\n"
    "/balance – Muapi credits"
)

AI_COMMANDS = {"image", "imagine", "video", "animate", "removebg", "upscale", "edit",
               "models", "ratio", "aisettings", "balance", "help"}

_api = None                    # Telegram API base, set by init()
_token = None
_jobs = []
_jobs_lock = threading.Lock()


class MuapiError(Exception):
    pass


def help_text():
    return "🤖 Doomsday bot\n\n" + (HELP_TICKETS if TICKETS_ENABLED else HELP_NO_TICKETS) + HELP


def init(token, tickets=True):
    global _api, _token, TICKETS_ENABLED
    TICKETS_ENABLED = tickets
    _token = token
    _api = f"https://api.telegram.org/bot{token}"


# ------------------------------------------------------------- telegram ----

def tg(method, data=None, files=None, timeout=60):
    payload = {}
    for k, v in (data or {}).items():
        if v is None:
            continue
        payload[k] = json.dumps(v) if isinstance(v, (dict, list)) else v
    r = requests.post(f"{_api}/{method}", data=payload, files=files, timeout=timeout)
    body = r.json()
    if not body.get("ok"):
        raise RuntimeError(f"Telegram {method}: {body.get('description')}")
    return body["result"]


def say(chat_id, text, buttons=None, reply_to=None):
    data = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true",
            "reply_to_message_id": reply_to}
    if buttons:
        data["reply_markup"] = {"inline_keyboard": buttons}
    try:
        return tg("sendMessage", data)
    except Exception:
        traceback.print_exc()
        return None


def edit(chat_id, message_id, text, buttons=None):
    data = {"chat_id": chat_id, "message_id": message_id, "text": text,
            "disable_web_page_preview": "true"}
    if buttons is not None:
        data["reply_markup"] = {"inline_keyboard": buttons}
    try:
        tg("editMessageText", data)
    except Exception as e:
        if "not modified" not in str(e):
            print("[ai] edit failed:", e)


def download_telegram_file(file_id):
    info = tg("getFile", {"file_id": file_id})
    url = f"https://api.telegram.org/file/bot{_token}/{info['file_path']}"
    r = requests.get(url, timeout=120)
    r.raise_for_status()
    return r.content


# ---------------------------------------------------------------- muapi ----

def _headers():
    return {"x-api-key": MUAPI_KEY}


def _err(resp):
    try:
        d = resp.json()
        detail = d.get("detail") or d.get("error") or d.get("message") or d
    except ValueError:
        detail = resp.text
    return f"{resp.status_code}: {str(detail)[:300]}"


def size_for_ratio(ratio, step, max_side, base=1024):
    try:
        rw, rh = (int(x) for x in ratio.split(":"))
    except ValueError:
        rw, rh = 1, 1
    w, h = (base * rw / rh, base) if rw >= rh else (base, base * rh / rw)
    scale = min(1.0, max_side / max(w, h))
    snap = lambda v: max(step, int(round(v * scale / step)) * step)
    return snap(w), snap(h)


def build_payload(model, prompt, ratio, image_url=None):
    payload = {}
    if prompt and not model.get("no_prompt"):
        payload["prompt"] = prompt
    if model["size"] == "ratio":
        ratios = model["ratios"]
        payload["aspect_ratio"] = ratio if ratio in ratios else model.get("default_ratio", ratios[0])
    elif model["size"] == "wh":
        payload["width"], payload["height"] = size_for_ratio(ratio, model["wh_step"], model["wh_max"])
    payload.update(model.get("extra", {}))
    if image_url:
        field = model.get("image_field", "image_url")
        payload[field] = [image_url] if field == "images_list" else image_url
    return payload


def muapi_upload(data, filename="photo.jpg"):
    r = requests.post(f"{MUAPI}/upload_file", headers=_headers(),
                      files={"file": (filename, data, "image/jpeg")}, timeout=300)
    if r.status_code != 200:
        raise MuapiError(f"Photo upload failed ({_err(r)})")
    body = r.json()
    url = body.get("url") or body.get("file_url") or (body.get("data") or {}).get("url")
    if not url:
        raise MuapiError("Photo upload worked but no file URL came back.")
    return url


def _outputs(result):
    outs = result.get("outputs") or result.get("images") or []
    if isinstance(outs, str):
        outs = [outs]
    if not outs:
        one = result.get("url") or (result.get("output") or {}).get("url")
        outs = [one] if one else []
    return [u for u in outs if isinstance(u, str) and u.startswith("http")]


def muapi_run(endpoint, payload, timeout_s, on_tick=None, sleep=time.sleep):
    """Submit a job, poll until done, return the output URLs."""
    r = requests.post(f"{MUAPI}/{endpoint}", headers=_headers(), json=payload, timeout=120)
    if r.status_code not in (200, 201, 202):
        raise MuapiError(f"Request rejected ({_err(r)})")
    sub = r.json()
    rid = sub.get("request_id") or sub.get("id")
    if not rid:
        return _outputs(sub)
    start = time.time()
    while time.time() - start < timeout_s:
        sleep(3)
        if on_tick:
            on_tick(int(time.time() - start))
        try:
            p = requests.get(f"{MUAPI}/predictions/{rid}/result", headers=_headers(), timeout=60)
        except requests.RequestException:
            continue
        if p.status_code >= 500:
            continue
        if p.status_code != 200:
            raise MuapiError(f"Status check failed ({_err(p)})")
        res = p.json()
        status = str(res.get("status", "")).lower()
        if status in ("completed", "succeeded", "success"):
            outs = _outputs(res)
            if not outs:
                raise MuapiError("Finished, but no output file came back.")
            return outs
        if status in ("failed", "error", "cancelled", "canceled"):
            e = res.get("error")
            if isinstance(e, dict):
                e = e.get("message")
            msg = f"Generation failed: {e or res.get('message') or 'unknown error'}"
            if (res.get("cost") or {}).get("refunded"):
                msg += " (credits were refunded)"
            raise MuapiError(msg)
    raise MuapiError(f"Timed out after {timeout_s // 60} min. Request ID: {rid}")


# ----------------------------------------------------------- cloudflare ----

def cf_run(model, prompt):
    """Free image generation on Cloudflare Workers AI. Returns JPEG bytes."""
    url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT}/ai/run/{model['cf_model']}"
    payload = {"prompt": prompt[:2048], **model.get("extra", {})}
    r = requests.post(url, headers={"Authorization": f"Bearer {CF_TOKEN}"}, json=payload, timeout=180)
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code != 200 or body.get("success") is False:
        errs = body.get("errors") or []
        detail = "; ".join(str(e.get("message", e)) for e in errs) or r.text[:200]
        if r.status_code == 429 or "neuron" in detail.lower() or "limit" in detail.lower():
            raise MuapiError("Today's free Cloudflare limit is used up. It resets daily. "
                             "Use /models to pick a paid Muapi model meanwhile.")
        raise MuapiError(f"Cloudflare error ({r.status_code}): {detail}")
    image = (body.get("result") or {}).get("image") or body.get("image")
    if not image:
        raise MuapiError("Cloudflare returned no image.")
    return base64.b64decode(image)


def send_image_bytes(chat_id, data, caption, reply_to=None):
    base = {"chat_id": chat_id, "caption": caption, "reply_to_message_id": reply_to}
    tg("sendPhoto", base, files={"photo": ("image.jpg", data)}, timeout=120)
    tg("sendDocument", {"chat_id": chat_id}, files={"document": ("image.jpg", data)}, timeout=120)


# ----------------------------------------------------------- sending -------

def _kind(url, ctype=""):
    path = url.split("?")[0].lower()
    if "video" in ctype or path.endswith((".mp4", ".mov", ".webm", ".m4v")):
        return "video"
    return "image"


def send_outputs(chat_id, urls, caption, reply_to=None):
    for i, url in enumerate(urls):
        cap = caption if i == 0 else None
        try:
            r = requests.get(url, timeout=300)
            r.raise_for_status()
            data = r.content
            if len(data) > TG_UPLOAD_LIMIT:
                raise ValueError("file too big for Telegram")
            kind = _kind(url, r.headers.get("content-type", ""))
            name = url.split("?")[0].rsplit("/", 1)[-1] or "output"
            base = {"chat_id": chat_id, "caption": cap, "reply_to_message_id": reply_to}
            if kind == "video":
                tg("sendVideo", {**base, "supports_streaming": "true"},
                   files={"video": (name, data)}, timeout=300)
            elif len(data) < 10 * 1024 * 1024:
                tg("sendPhoto", base, files={"photo": (name, data)}, timeout=120)
                # Telegram compresses photos, so also send the full-quality file
                tg("sendDocument", {"chat_id": chat_id}, files={"document": (name, data)}, timeout=120)
            else:
                tg("sendDocument", base, files={"document": (name, data)}, timeout=300)
        except Exception as e:
            print("[ai] could not send file:", url, e)
            say(chat_id, (cap + "\n" if cap else "") + f"Download: {url}")


# --------------------------------------------------------------- jobs ------

def _job(chat_id, reply_to, category, model_key, prompt, photo_id, ratio):
    model = MODELS[category][model_key]
    status = say(chat_id, f"⏳ {model['name']}: starting…", reply_to=reply_to)
    sid = status["message_id"] if status else None
    last = [0]

    def tick(elapsed):
        if sid and elapsed - last[0] >= 20:
            last[0] = elapsed
            edit(chat_id, sid, f"⏳ {model['name']}: working… {elapsed}s")

    try:
        caption = model["name"] + (f"\n{prompt[:900]}" if prompt and not model.get("no_prompt") else "")
        if model.get("provider") == "cloudflare":
            print(f"[ai] cloudflare {model['cf_model']}")
            data = cf_run(model, prompt)
            send_image_bytes(chat_id, data, caption, reply_to)
            if sid:
                try:
                    tg("deleteMessage", {"chat_id": chat_id, "message_id": sid})
                except Exception:
                    pass
            return
        image_url = None
        if photo_id:
            if sid:
                edit(chat_id, sid, "⏳ Uploading your photo…")
            image_url = muapi_upload(download_telegram_file(photo_id))
        payload = build_payload(model, prompt, ratio, image_url)
        print(f"[ai] {model['endpoint']} {dict((k, v) for k, v in payload.items() if k != 'prompt')}")
        urls = muapi_run(model["endpoint"], payload, TIMEOUTS[category], tick)
        if sid:
            edit(chat_id, sid, "📤 Sending…")
        send_outputs(chat_id, urls, caption, reply_to)
        if sid:
            try:
                tg("deleteMessage", {"chat_id": chat_id, "message_id": sid})
            except Exception:
                pass
    except MuapiError as e:
        _report(chat_id, sid, f"❌ {e}")
    except Exception as e:
        traceback.print_exc()
        _report(chat_id, sid, f"❌ Something went wrong: {e}")


def _report(chat_id, sid, text):
    if sid:
        edit(chat_id, sid, text)
    else:
        say(chat_id, text)


def start_job(state, chat_id, reply_to, category, prompt, photo_id=None, model_key=None):
    key = model_key or get_setting(state, category)
    if MODELS[category][key].get("provider") == "cloudflare":
        if not CF_READY:
            say(chat_id, "⚠️ The free model needs the CF_ACCOUNT_ID and CF_API_TOKEN secrets. "
                         "Use /models to pick another model meanwhile.")
            return
    elif not MUAPI_KEY:
        say(chat_id, "⚠️ This model needs the MUAPI_API_KEY secret.")
        return
    with _jobs_lock:
        _jobs[:] = [t for t in _jobs if t.is_alive()]
        if len(_jobs) >= MAX_JOBS:
            say(chat_id, f"⏳ {MAX_JOBS} jobs are already running. Try again when one finishes.")
            return
        t = threading.Thread(target=_job, daemon=True,
                             args=(chat_id, reply_to, category, key, prompt, photo_id,
                                   get_setting(state, "ratio")))
        t.start()
        _jobs.append(t)


def running_jobs():
    with _jobs_lock:
        return sum(t.is_alive() for t in _jobs)


def wait_for_jobs(max_seconds):
    """Let running generations finish before the program exits."""
    end = time.time() + max_seconds
    while running_jobs() and time.time() < end:
        time.sleep(2)


# ------------------------------------------------------------- settings ----

def get_setting(state, key):
    value = state.get("ai_settings", {}).get(key, DEFAULTS[key])
    if key in MODELS and value not in MODELS[key]:
        value = DEFAULTS[key]
    return value


def set_setting(state, key, value):
    state.setdefault("ai_settings", {})[key] = value


# ------------------------------------------------------------- routing -----

def _photo_id(msg):
    if not msg:
        return None
    if msg.get("photo"):
        return msg["photo"][-1]["file_id"]
    doc = msg.get("document") or {}
    if str(doc.get("mime_type", "")).startswith("image/"):
        return doc["file_id"]
    return None


def _split_command(text):
    """'/video@DoomsdayBot a cat' -> ('video', 'a cat')"""
    head, _, rest = text.strip().partition(" ")
    return head[1:].split("@")[0].lower(), rest.strip()


def _photo_action(state, chat_id, msg_id, action, prompt, photo_id):
    if action == "animate":
        start_job(state, chat_id, msg_id, "animate", prompt or "natural, smooth motion", photo_id)
    elif action in ("removebg", "upscale"):
        start_job(state, chat_id, msg_id, "tools", None, photo_id, model_key=action)
    else:
        start_job(state, chat_id, msg_id, "edit", prompt, photo_id)


def handle_message(msg, state):
    """Returns True if this was an AI message (photo or AI command).
    False means: not ours, let the ticket bot answer."""
    chat_id = msg["chat"]["id"]
    msg_id = msg.get("message_id")
    photo_id = _photo_id(msg)

    if photo_id:
        caption = (msg.get("caption") or "").strip()
        if caption.startswith("/"):
            cmd, rest = _split_command(caption)
            if cmd in ("animate", "video"):
                _photo_action(state, chat_id, msg_id, "animate", rest, photo_id)
                return True
            if cmd in ("removebg", "upscale"):
                _photo_action(state, chat_id, msg_id, cmd, "", photo_id)
                return True
            if cmd == "edit":
                caption = rest
        if caption:
            _photo_action(state, chat_id, msg_id, "edit", caption, photo_id)
            return True
        state["ai_last_photo"] = photo_id
        say(chat_id, "What should I do with this photo?\n"
                     "(To edit it, send it again with a caption describing the change.)",
            buttons=[[{"text": "🎞 Animate", "callback_data": "ai:act:animate"},
                      {"text": "✂️ Remove BG", "callback_data": "ai:act:removebg"}],
                     [{"text": "🔍 Upscale", "callback_data": "ai:act:upscale"}]],
            reply_to=msg_id)
        return True

    text = (msg.get("text") or "").strip()
    if not text.startswith("/"):
        return False
    cmd, rest = _split_command(text)
    if cmd not in AI_COMMANDS:
        return False

    if cmd == "help":
        say(chat_id, help_text())
    elif cmd in ("image", "imagine"):
        if rest:
            start_job(state, chat_id, msg_id, "image", rest)
        else:
            say(chat_id, "Usage: /image a red bicycle in the rain")
    elif cmd == "video":
        if rest:
            start_job(state, chat_id, msg_id, "video", rest)
        else:
            say(chat_id, "Usage: /video a cat surfing a wave at sunset")
    elif cmd in ("animate", "removebg", "upscale", "edit"):
        replied = _photo_id(msg.get("reply_to_message"))
        if not replied:
            say(chat_id, f"Send a photo with the caption /{cmd}, or reply to a photo with /{cmd}.")
        elif cmd == "edit" and not rest:
            say(chat_id, "Usage: reply to a photo with /edit <what to change>")
        else:
            _photo_action(state, chat_id, msg_id, cmd, rest, replied)
    elif cmd == "models":
        say(chat_id, "Which model do you want to change?",
            buttons=[[{"text": label, "callback_data": f"ai:cat:{c}"}] for c, label in LABELS.items()])
    elif cmd == "ratio":
        cur = get_setting(state, "ratio")
        btns = [{"text": ("✅ " if r == cur else "") + r, "callback_data": f"ai:ratio:{r}"} for r in RATIOS]
        say(chat_id, "Pick an aspect ratio (models that don't support it use their default):",
            buttons=[btns[i:i + 3] for i in range(0, len(btns), 3)])
    elif cmd == "aisettings":
        lines = [f"{LABELS[c]}: {MODELS[c][get_setting(state, c)]['name']}" for c in LABELS]
        lines.append(f"📐 Ratio: {get_setting(state, 'ratio')}")
        say(chat_id, "\n".join(lines))
    elif cmd == "balance":
        _balance(chat_id)
    return True


def _balance(chat_id):
    if not MUAPI_KEY:
        say(chat_id, "⚠️ MUAPI_API_KEY isn't set.")
        return
    try:
        r = requests.get(f"{MUAPI}/account/balance", headers=_headers(), timeout=30)
    except requests.RequestException as e:
        say(chat_id, f"❌ Couldn't reach Muapi: {e}")
        return
    if r.status_code != 200:
        say(chat_id, f"❌ {_err(r)}")
        return
    d = r.json()
    text = "\n".join(f"{k}: {v}" for k, v in d.items()) if isinstance(d, dict) else str(d)
    say(chat_id, f"💰 Muapi balance\n{text}")


def handle_callback(cq, state):
    """Button presses. Only call this for your own chat."""
    data = cq.get("data") or ""
    msg = cq.get("message") or {}
    chat_id = msg.get("chat", {}).get("id")
    mid = msg.get("message_id")
    try:
        tg("answerCallbackQuery", {"callback_query_id": cq["id"]})
    except Exception:
        pass
    if not data.startswith("ai:") or chat_id is None:
        return
    _, kind, value = data.split(":", 2)

    if kind == "cat" and value in LABELS:
        cur = get_setting(state, value)
        edit(chat_id, mid, f"{LABELS[value]} model:",
             buttons=[[{"text": ("✅ " if k == cur else "") + m["name"], "callback_data": f"ai:set:{value}:{k}"}]
                      for k, m in MODELS[value].items()])
    elif kind == "set":
        cat, _, key = value.partition(":")
        if cat in LABELS and key in MODELS[cat]:
            set_setting(state, cat, key)
            edit(chat_id, mid, f"✅ {LABELS[cat]} model set to {MODELS[cat][key]['name']}")
    elif kind == "ratio" and value in RATIOS:
        set_setting(state, "ratio", value)
        edit(chat_id, mid, f"✅ Aspect ratio set to {value}")
    elif kind == "act":
        photo_id = state.get("ai_last_photo")
        if not photo_id:
            edit(chat_id, mid, "I lost that photo. Please send it again.")
            return
        edit(chat_id, mid, {"animate": "🎞 Animating…", "removebg": "✂️ Removing background…",
                            "upscale": "🔍 Upscaling…"}.get(value, "Working…"))
        _photo_action(state, chat_id, None, value, "", photo_id)
