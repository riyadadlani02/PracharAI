"""WhatsApp Business Cloud API: receive owner messages, reply with the same cards the web chat shows."""
import hashlib
import hmac
import logging
import os
import secrets
import threading

import httpx

from . import brain, db, engine

log = logging.getLogger("prachar.whatsapp")
GRAPH = "https://graph.facebook.com/v27.0"
TOKEN = os.getenv("WA_TOKEN", "").strip()
PHONE_ID = os.getenv("WA_PHONE_NUMBER_ID", "").strip()
APP_SECRET = os.getenv("WA_APP_SECRET", "").strip()
VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN", "").strip()


def enabled():
    return bool(TOKEN and PHONE_ID)


def signature_ok(body: bytes, header: str) -> bool:
    if not APP_SECRET:
        return False
    expected = "sha256=" + hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header or "")


def _send_raw(body):
    r = httpx.post(f"{GRAPH}/{PHONE_ID}/messages", headers={"Authorization": f"Bearer {TOKEN}"}, json=body, timeout=30)
    if r.status_code >= 400:
        log.error("WhatsApp send failed %s: %s", r.status_code, r.text)


def self_check():
    """Log what the token can reach (never the token), so a misconfigured setup shows up in the logs."""
    if not enabled():
        return
    try:
        d = httpx.get(f"{GRAPH}/debug_token", params={"input_token": TOKEN, "access_token": TOKEN}, timeout=30).json().get("data", {})
        wa = {g["scope"]: g.get("target_ids") for g in d.get("granular_scopes", []) if g["scope"].startswith("whatsapp")}
        phone = httpx.get(f"{GRAPH}/{PHONE_ID}", params={"fields": "display_phone_number"},
                          headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30).json()
        log.info("WhatsApp self-check: valid=%s expires=%s type=%s whatsapp_scopes=%s phone=%s",
                 d.get("is_valid"), d.get("expires_at"), d.get("type"), wa,
                 phone.get("display_phone_number") or phone.get("error", {}).get("message", "")[:120])
    except Exception as e:
        log.warning("WhatsApp self-check failed: %s", e)


def _send(to, payload):
    _send_raw({"messaging_product": "whatsapp", "to": to, **payload})


def _download(media_id):
    h = {"Authorization": f"Bearer {TOKEN}"}
    meta = httpx.get(f"{GRAPH}/{media_id}", headers=h, timeout=30).json()
    r = httpx.get(meta["url"], headers=h, timeout=60)
    r.raise_for_status()
    return r.content, meta.get("mime_type", "audio/ogg")


def card_to_messages(card):
    """WhatsApp has no rich cards: text bodies plus up to 3 reply buttons (titles max 20 chars)."""
    t = card["type"]
    if t == "text":
        body = card["text"]
    elif t == "trends":
        body = f"*{card['title']}*\n" + "\n".join(f"• {x['format']}: {x['hook']}\n  {x['url']}" for x in card["items"]) + \
            ("\n" + " ".join(card["hashtags"]) if card["hashtags"] else "")
    elif t in ("insights", "plan"):
        lines = card["items"] if t == "insights" else [f"{d}: {a}" for d, a in card["items"]]
        head = f"*{card['title']}*" + (f"\n_{card['peers']}_" if t == "insights" else "")
        body = head + "\n" + "\n".join(f"• {x}" for x in lines)
    elif t == "post":
        body = f"*{card['title']}*\n\n{card['caption']}\n\n" + "\n".join(f"🛡️ {c}" for c in card["checks"])
        image = {"type": "image", "image": {"link": engine.BASE_URL + card["image"].replace(".svg", ".jpg")}}
        return [{"type": "interactive", "interactive": {
            "type": "button", "header": image, "body": {"text": body[:1024]},
            "action": {"buttons": [{"type": "reply", "reply": {"id": b["id"], "title": b["title"][:20]}}
                                   for b in card["buttons"][:3]]}}}]
    elif t == "published":
        body = (f"*{card['title']}*\n" + "\n".join(
                    f"{c['name']}: {c['status']}" + (f" {c['url']}" if c["url"] else "") for c in card["channels"]) +
                f"\n\n{card['link_label']}: {card['link']}\n{card['code_label']}: {card['code']}" +
                (f"\n\n_{card['note']}_" if card["note"] else ""))
    elif t == "report":
        body = f"*{card['title']}*\n" + "\n".join(
            f"{m['label']}: *{m['value']}* ({m['note']})" for m in card["metrics"]
        ) + f"\n{card['sales_label']}: *{card['sales']}* ({card['sales_note']})"
    else:
        return []
    buttons = card.get("buttons") or []
    if not buttons:
        return [{"type": "text", "text": {"body": body[:4096]}}]
    return [{"type": "interactive", "interactive": {
        "type": "button", "body": {"text": body[:1024]},
        "action": {"buttons": [{"type": "reply", "reply": {"id": b["id"], "title": b["title"][:20]}} for b in buttons[:3]]},
    }}]


def process(payload: dict):
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for m in change.get("value", {}).get("messages", []):
                try:
                    _process_one(m)
                except Exception:
                    log.exception("failed to handle WhatsApp message %s", m.get("id"))


SIGNUP = {
    "hi": {"ask": "नमस्ते! 🙏 मैं PracharAI हूँ, आपका मार्केटिंग मैनेजर। शुरू करने के लिए एक मैसेज या वॉइस नोट में बताइए: "
                  "दुकान का नाम, आपका काम क्या है (सैलून, कैफ़े, क्लिनिक, कोचिंग, जिम या दुकान) और कौन सा शहर।",
           "missing": "बस यह और बताइए: {fields}", "fields": {"name": "दुकान का नाम", "category": "काम क्या है", "city": "शहर"},
           "done": "✅ {name}, {city} जुड़ गया! अब इस हफ़्ते का ऑफर बताइए, बोलकर या लिखकर।",
           "web": "नमस्ते! PracharAI इस्तेमाल करने के लिए पहले अपना बिज़नेस जोड़ें: {link}",
           "voice": "माफ़ कीजिए, वॉइस नोट समझ नहीं आया। कृपया लिखकर भेजें।"},
    "en": {"ask": "Hello! 🙏 I'm PracharAI, your marketing manager. To start, send one message or voice note with: "
                  "your shop's name, what you do (salon, café, clinic, coaching, gym or shop) and your city.",
           "missing": "Just tell me: {fields}", "fields": {"name": "shop name", "category": "what you do", "city": "city"},
           "done": "✅ {name}, {city} is set up! Now tell me this week's offer, by voice note or text.",
           "web": "Hello! Add your business first: {link}",
           "voice": "Sorry, I could not process that voice note. Please type it."},
}


def _incoming_text(m):
    """Text of a text or voice message; None for other kinds; '' when a voice note can't be transcribed."""
    kind = m.get("type")
    if kind == "text":
        return m["text"]["body"]
    if kind == "audio":
        audio, mime = _download(m["audio"]["id"])
        return brain.transcribe(audio, mime)
    return None


def _signup(sender, msg):
    """New numbers sign up in the chat: Claude reads name, type and city from whatever they send."""
    lang = brain.detect_lang(msg or "", "en")  # Devanagari → Hindi posts, otherwise English
    s = SIGNUP[lang]
    if not brain._client():
        return [engine.text(s["web"].format(link=f"{engine.BASE_URL}/?phone={sender}"))]
    got = brain.signup_details(msg) if msg else None
    missing = [k for k in ("name", "category", "city") if not (got or {}).get(k)]
    if len(missing) == 3:  # first hello: we don't know their language yet, so ask in both
        return [engine.text(SIGNUP["hi"]["ask"] + "\n\n" + SIGNUP["en"]["ask"])]
    if missing:
        return [engine.text(s["missing"].format(fields=", ".join(s["fields"][k] for k in missing)))]
    fields = {"name": got["name"][:60], "category": got["category"], "city": got["city"][:40], "phone": sender,
              "lang": lang, "token": secrets.token_urlsafe(24)}
    db.run(f"INSERT INTO businesses ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})", *fields.values())
    threading.Thread(target=brain.trends, args=(fields, lang), daemon=True).start()  # ready by the first offer
    return [engine.text(s["done"].format(**fields))]


def _typing(message_id):
    """Marks the message read and shows 'typing…' while Claude works (WhatsApp hides it after 25 s or on reply)."""
    _send_raw({"messaging_product": "whatsapp", "status": "read", "message_id": message_id,
               "typing_indicator": {"type": "text"}})


def _process_one(m):
    sender = m["from"]
    if "id" in m:
        _typing(m["id"])
    biz = db.business_by_phone(sender)
    if not biz:
        # ponytail: each message is read on its own; a partial answer is asked again for the missing parts only
        msg = _incoming_text(m)
        cards = _signup(sender, msg)
    elif m.get("type") == "interactive":
        cards = engine.handle(biz, button=m["interactive"]["button_reply"]["id"])
    else:
        msg = _incoming_text(m)
        if msg is None:
            return
        cards = engine.handle(biz, message=msg) if msg else [engine.text(SIGNUP[biz["lang"]]["voice"])]
    for card in cards:
        for msg in card_to_messages(card):
            _send(sender, msg)
