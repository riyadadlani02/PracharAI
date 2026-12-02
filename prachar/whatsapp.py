"""WhatsApp Business Cloud API: receive owner messages, reply with the same cards the web chat shows."""
import hashlib
import hmac
import logging
import os

import httpx

from . import brain, db, engine

log = logging.getLogger("prachar.whatsapp")
GRAPH = "https://graph.facebook.com/v21.0"
TOKEN = os.getenv("WA_TOKEN", "")
PHONE_ID = os.getenv("WA_PHONE_NUMBER_ID", "")
APP_SECRET = os.getenv("WA_APP_SECRET", "")
VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN", "")


def enabled():
    return bool(TOKEN and PHONE_ID)


def signature_ok(body: bytes, header: str) -> bool:
    if not APP_SECRET:
        return False
    expected = "sha256=" + hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header or "")


def _send(to, payload):
    r = httpx.post(f"{GRAPH}/{PHONE_ID}/messages", headers={"Authorization": f"Bearer {TOKEN}"},
                   json={"messaging_product": "whatsapp", "to": to, **payload}, timeout=30)
    if r.status_code >= 400:
        log.error("WhatsApp send failed %s: %s", r.status_code, r.text)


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
        body = (f"*{card['title']}*\n\n{card['caption']}\n\n🖼️ {engine.BASE_URL}{card['image']}\n\n"
                + "\n".join(f"🛡️ {c}" for c in card["checks"]))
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


def _process_one(m):
    sender = m["from"]
    biz = db.business_by_phone(sender)
    if not biz:
        _send(sender, {"type": "text", "text": {"body":
              f"नमस्ते! PracharAI इस्तेमाल करने के लिए पहले अपना बिज़नेस जोड़ें: {engine.BASE_URL}/?phone={sender}\n"
              f"Hello! Add your business first: {engine.BASE_URL}/?phone={sender}"}})
        return
    kind = m.get("type")
    if kind == "text":
        cards = engine.handle(biz, message=m["text"]["body"])
    elif kind == "interactive":
        cards = engine.handle(biz, button=m["interactive"]["button_reply"]["id"])
    elif kind == "audio":
        audio, mime = _download(m["audio"]["id"])
        heard = brain.transcribe(audio, mime)
        cards = engine.handle(biz, message=heard) if heard else [engine.text(
            "माफ़ कीजिए, वॉइस नोट समझ नहीं आया। कृपया लिखकर भेजें।" if biz["lang"] == "hi"
            else "Sorry, I could not process that voice note. Please type it.")]
    else:
        return
    for card in cards:
        for msg in card_to_messages(card):
            _send(sender, msg)
