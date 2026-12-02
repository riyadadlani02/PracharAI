"""Channel-agnostic conversation: one owner message in, a list of reply cards out.

The web chat and the WhatsApp webhook both call `handle` and render the cards their own way.
"""
import json
import os
import random
import re
import unicodedata
from xml.sax.saxutils import escape

from . import brain, channels, db

BASE_URL = (os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "http://localhost:8000").rstrip("/")
CHANNELS = ["Instagram", "Facebook", "Google Business Profile", "WhatsApp Status"]

T = {
    "hi": {
        "heard": "सुना", "trending": "अभी क्या वायरल है", "insights": "आपके जैसे बिज़नेस में क्या चला", "plan": "इस हफ़्ते का प्लान",
        "ready": "आपकी पोस्ट तैयार है", "approve": "✅ मंज़ूर", "change": "✏️ बदलाव", "report": "📈 रिपोर्ट",
        "change_ask": "क्या बदलना है? बोलकर या लिखकर बताइए।",
        "live": "पोस्ट लाइव हो गई", "track": "ग्राहकों के लिए लिंक", "coupon": "कूपन",
        "sim": "डेमो वाले चैनल खाता जुड़ते ही असली पोस्ट करेंगे।",
        "st": {"live": "✅ लाइव", "simulated": "○ डेमो, खाता जुड़ा नहीं", "failed": "⚠️ नहीं हो पाया",
               "manual": "📲 इमेज सेव करके अपने स्टेटस पर लगाएँ"},
        "redeemed": "✅ कूपन {code} दर्ज हो गया। इस हफ़्ते अब तक {n} बार इस्तेमाल हुआ।",
        "already": "यह पोस्ट पहले ही लाइव है।", "empty": "एक छोटा वॉइस नोट या मैसेज भेजिए, जैसे आपका ऑफर क्या है।",
        "rep": "हफ़्ते की रिपोर्ट", "enq": "पूछताछ (लिंक क्लिक)", "red": "कूपन इस्तेमाल", "sales": "अनुमानित बिक्री",
        "base": "शुरुआत से पहले: {n} पूछताछ/हफ़्ता", "none": "इस हफ़्ते अभी कोई लाइव पोस्ट नहीं है। अपना ऑफर बताइए!",
        "per": "{n} कूपन × औसत बिल ₹{t}",
    },
    "en": {
        "heard": "Heard", "trending": "Trending right now", "insights": "What worked for businesses like yours", "plan": "This week's plan",
        "ready": "Your post is ready", "approve": "✅ Approve", "change": "✏️ Change", "report": "📈 Report",
        "change_ask": "What should I change? Send a voice note or type it.",
        "live": "Your post is live", "track": "Link for customers", "coupon": "Coupon",
        "sim": "Channels marked demo post for real once their account is connected.",
        "st": {"live": "✅ Live", "simulated": "○ Demo, account not connected", "failed": "⚠️ Failed",
               "manual": "📲 Save the image and post it to your Status"},
        "redeemed": "✅ Coupon {code} recorded. Used {n} times so far this week.",
        "already": "This post is already live.", "empty": "Send a short voice note or message about your offer.",
        "rep": "Weekly report", "enq": "Enquiries (link clicks)", "red": "Coupons used", "sales": "Estimated sales",
        "base": "Before PracharAI: {n} enquiries/week", "none": "No live post this week yet. Tell me your offer!",
        "per": "{n} coupons × average bill ₹{t}",
    },
}
REPORT_WORDS = {"report", "रिपोर्ट", "riport"}


def text(t):
    return {"type": "text", "text": t}


def _new_code(name):
    stem = re.sub(r"[^A-Za-z]", "", name).upper()[:5] or "PR"
    while True:
        code = f"{stem}{random.randint(10, 99)}"
        if not db.campaign_by_code(code):
            return code


def handle(biz, message=None, button=None):
    lang = biz["lang"]
    if button:
        action, _, arg = button.partition(":")
        if action == "approve":
            return publish(biz, int(arg))
        if action == "change":
            db.run("UPDATE businesses SET state = ? WHERE id = ?", f"change:{int(arg)}", biz["id"])
            return [text(T[lang]["change_ask"])]
        if action == "report":
            return [report(biz)]
        return []

    msg = (message or "").strip()
    if not msg:
        return [text(T[lang]["empty"])]
    lang = brain.detect_lang(msg, biz["lang"])

    if biz["state"].startswith("change:"):
        db.run("UPDATE businesses SET state = '' WHERE id = ?", biz["id"])
        prev = db.campaign(int(biz["state"].split(":")[1]))
        if prev and prev["business_id"] == biz["id"] and prev["status"] == "draft":
            return draft(biz, prev["brief"], lang, previous=prev, feedback=msg)

    if msg.lower() in REPORT_WORDS:
        return [report(biz)]

    camp = db.campaign_by_code(msg.upper()) if " " not in msg else None
    if camp and camp["business_id"] == biz["id"]:
        return redeem(biz, camp)

    return draft(biz, msg, lang)


def draft(biz, brief, lang, previous=None, feedback=None):
    code = previous["code"] if previous else _new_code(biz["name"])
    trending = brain.trends(biz, lang)
    data, pb = brain.generate(biz, brief, lang, code, previous=previous and previous["data"], feedback=feedback,
                              trending=trending)
    if previous:
        db.run("UPDATE campaigns SET data = ?, lang = ? WHERE id = ?", json.dumps(data, ensure_ascii=False), lang, previous["id"])
        cid = previous["id"]
    else:
        cid = db.run("INSERT INTO campaigns (business_id, brief, lang, code, data) VALUES (?, ?, ?, ?, ?)",
                     biz["id"], brief, lang, code, json.dumps(data, ensure_ascii=False))
    s = T[lang]
    post = {
        "type": "post", "campaign_id": cid, "title": s["ready"], "image": f"/creative/{cid}.svg",
        "caption": data["post"]["caption"], "channels": CHANNELS, "checks": data["compliance"],
        "buttons": [{"id": f"approve:{cid}", "title": s["approve"]}, {"id": f"change:{cid}", "title": s["change"]}],
    }
    if previous:
        return [post]
    return [
        text(f"{s['heard']}: “{brief}”\n{data['understood']}"),
        {"type": "insights", "title": s["insights"], "peers": pb["peers"][lang], "items": data["insights"]},
        *([{"type": "trends", "title": s["trending"], "items": trending["items"], "hashtags": trending["hashtags"]}]
          if trending else []),
        {"type": "plan", "title": s["plan"], "items": [[p["day"], p["action"]] for p in data["plan"]]},
        post,
    ]


def publish(biz, cid):
    camp = db.campaign(cid)
    if not camp or camp["business_id"] != biz["id"]:
        return []
    s = T[camp["lang"]]
    if camp["status"] == "published":
        return [text(s["already"])]
    db.run("UPDATE campaigns SET status = 'published', published_at = datetime('now') WHERE id = ?", cid)
    link = f"{BASE_URL}/c/{camp['code']}"
    results = channels.post_all(biz, f"{BASE_URL}/creative/{cid}.jpg", camp["data"]["post"]["caption"], link, camp["lang"])
    rows = [{"name": r["name"], "status": s["st"][r["status"]], "url": r.get("url"), "error": r.get("error")} for r in results]
    note = s["sim"] if any(r["status"] == "simulated" for r in results) else ""
    return [{"type": "published", "title": s["live"], "channels": rows, "note": note,
             "link": link, "link_label": s["track"], "code": camp["code"],
             "code_label": s["coupon"], "buttons": [{"id": "report:", "title": s["report"]}]}]


def redeem(biz, camp):
    db.run("INSERT INTO events (campaign_id, kind) VALUES (?, 'redeem')", camp["id"])
    n = db.one("SELECT COUNT(*) n FROM events WHERE campaign_id = ? AND kind = 'redeem' "
               "AND created_at >= datetime('now', '-7 days')", camp["id"])["n"]
    return [text(T[biz["lang"]]["redeemed"].format(code=camp["code"], n=n))]


def report(biz):
    s = T[biz["lang"]]
    rows = db.all_(
        "SELECT c.code, "
        "SUM(e.kind = 'click') clicks, SUM(e.kind = 'redeem') redeems "
        "FROM campaigns c LEFT JOIN events e ON e.campaign_id = c.id AND e.created_at >= datetime('now', '-7 days') "
        "WHERE c.business_id = ? AND c.status = 'published' GROUP BY c.id ORDER BY c.id DESC", biz["id"])
    if not rows:
        return text(s["none"])
    clicks = sum(r["clicks"] or 0 for r in rows)
    redeems = sum(r["redeems"] or 0 for r in rows)
    return {
        "type": "report", "title": f"{s['rep']} · {biz['name']}",
        "metrics": [{"label": s["enq"], "value": clicks, "note": s["base"].format(n=biz["baseline_enquiries"])},
                    {"label": s["red"], "value": redeems, "note": ", ".join(r["code"] for r in rows)}],
        "sales": f"₹{redeems * biz['avg_ticket']:,}", "sales_label": s["sales"],
        "sales_note": s["per"].format(n=redeems, t=f"{biz['avg_ticket']:,}"),
    }


def _rgb(h):
    return [int(h[i:i + 2], 16) for i in (1, 3, 5)]


def _hex(rgb):
    return "#" + "".join(f"{max(0, min(255, round(v))):02x}" for v in rgb)


def _mix(a, b, t):
    return _hex([x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b))])


def _deep(h):
    """Darken a shop colour until white text on it stays readable."""
    while sum(c * w for c, w in zip(_rgb(h), (0.299, 0.587, 0.114))) > 110:
        h = _mix(h, "#000000", 0.15)
    return h


def _vlen(text):
    """Visible width in letters: Devanagari vowel signs and viramas take no column of their own."""
    return sum(not unicodedata.category(ch).startswith("M") for ch in text)


def _wrap(text, width, max_lines):
    lines, cur = [], ""
    for word in str(text).split():
        if cur and _vlen(cur) + 1 + _vlen(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    lines.append(cur)
    if len(lines) == 2:  # balance the break so no word is left alone on the second line
        words = str(text).split()
        best = min(range(1, len(words)), key=lambda k: max(_vlen(" ".join(words[:k])), _vlen(" ".join(words[k:]))))
        lines = [" ".join(words[:best]), " ".join(words[best:])]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1].rstrip(" ,.–-") + "…"
    return lines


def _mandala(cx, cy):
    rings = []
    for r, n, rx, ry in ((300, 24, 70, 22), (200, 16, 56, 18), (110, 12, 40, 14)):
        rings += [f'<ellipse cx="{cx + r}" cy="{cy}" rx="{rx}" ry="{ry}" transform="rotate({360 * k / n:.1f} {cx} {cy})"/>'
                  for k in range(n)]
    rings += [f'<circle cx="{cx}" cy="{cy}" r="{r}"/>' for r in (40, 150, 250, 360)]
    return "".join(rings)


def _sparkles(seed, color):
    rnd = random.Random(seed)
    out = []
    for _ in range(9):
        x, y, s = rnd.randint(560, 1020), rnd.randint(60, 520), rnd.randint(8, 18)
        out.append(f'<path d="M{x} {y - s}Q{x} {y} {x + s} {y}Q{x} {y} {x} {y + s}Q{x} {y} {x - s} {y}Q{x} {y} {x} {y - s}Z" fill="{color}"/>')
    return "".join(out)


def creative_svg(camp, biz):
    """1080×1080 post. Fonts resolve from the page it is inlined into (Bricolage Grotesque + Mukta)."""
    p, hi = camp["data"]["post"], camp["lang"] == "hi"
    e = lambda v: escape(str(v), {'"': "&quot;", "'": "&apos;"})  # values also land in attributes
    c1, c2 = _deep(biz["color1"]), _deep(biz["color2"])
    glow, gold = _mix(biz["color2"], "#ffffff", 0.35), _mix(biz["color2"], "#ffe7a8", 0.55)
    head = _wrap(p["headline"], 18, 2)
    head_size = 96 if len(head) == 1 else 84
    sub = _wrap(p["offer_sub"], 34, 2)
    big = str(p["offer_big"])
    big_size = min(250, int(1560 / max(_vlen(big), 1)))
    # Offer block rests on the coupon and the headline hangs from the top; the mandala fills between.
    sub_y = 800 - 58 * (len(sub) - 1)
    big_y = sub_y - 132
    code = camp["code"]
    sparkle = _sparkles(camp["id"], gold) if brain.season() == "festive" else ""
    font = "'Bricolage Grotesque','Mukta','Noto Sans Devanagari',system-ui,sans-serif"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 1080" role="img" aria-label="{e(p['headline'])}">
<defs>
<linearGradient id="bg{camp['id']}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{c1}"/><stop offset="1" stop-color="{c2}"/></linearGradient>
<radialGradient id="gl{camp['id']}" cx="0.85" cy="0.15" r="0.6"><stop offset="0" stop-color="{glow}" stop-opacity="0.55"/><stop offset="1" stop-color="{glow}" stop-opacity="0"/></radialGradient>
<mask id="tk{camp['id']}"><rect x="84" y="852" width="560" height="144" rx="26" fill="#fff"/><circle cx="264" cy="852" r="18" fill="#000"/><circle cx="264" cy="996" r="18" fill="#000"/></mask>
</defs>
<rect width="1080" height="1080" fill="url(#bg{camp['id']})"/>
<rect width="1080" height="1080" fill="url(#gl{camp['id']})"/>
<g fill="none" stroke="#ffffff" stroke-opacity="0.16" stroke-width="2.5">{_mandala(930, 170)}</g>
{sparkle}
<g font-family="{font}" fill="#ffffff">
<rect x="84" y="84" width="{min(912, 84 + 17 * _vlen(biz['name'] + biz['city']))}" height="64" rx="32" fill="#ffffff" fill-opacity="0.16"/>
<text x="116" y="126" font-size="28" font-weight="600" letter-spacing="2">{e(biz['name'])} · {e(biz['city'])}</text>
{"".join(f'<text x="84" y="{250 + (head_size + 8) * i}" font-size="{head_size}" font-weight="800" letter-spacing="-1">{e(line)}</text>' for i, line in enumerate(head))}
<path d="M90 {big_y + 62:.0f} Q 420 {big_y + 40:.0f} 760 {big_y + 58:.0f}" stroke="{gold}" stroke-width="12" stroke-linecap="round" fill="none"/>
<text x="80" y="{big_y:.0f}" font-size="{big_size}" font-weight="800" letter-spacing="-4">{e(big)}</text>
{"".join(f'<text x="84" y="{sub_y + 58 * i:.0f}" font-size="46" font-weight="600" fill-opacity="0.94">{e(line)}</text>' for i, line in enumerate(sub))}
<g mask="url(#tk{camp['id']})"><rect x="84" y="852" width="560" height="144" rx="26" fill="#ffffff"/><rect x="84" y="852" width="180" height="144" fill="{gold}"/></g>
<line x1="264" y1="876" x2="264" y2="972" stroke="{c1}" stroke-opacity="0.35" stroke-width="3" stroke-dasharray="8 8"/>
<text x="174" y="935" text-anchor="middle" font-size="30" font-weight="800" fill="{c1}">{"कूपन" if hi else "COUPON"}</text>
<text x="454" y="947" text-anchor="middle" font-size="{60 if len(code) <= 8 else 48}" font-weight="800" fill="#141414" letter-spacing="5">{e(code)}</text>
<rect x="672" y="884" width="324" height="80" rx="40" fill="#ffffff" fill-opacity="0.12" stroke="#ffffff" stroke-opacity="0.7" stroke-width="2.5"/>
<text x="834" y="934" text-anchor="middle" font-size="28" font-weight="600">{"WhatsApp पर बुक करें" if hi else "Book on WhatsApp"} <tspan fill="{gold}" font-weight="800">→</tspan></text>
</g></svg>"""


FONTS = os.path.join(os.path.dirname(__file__), "fonts")


def creative_jpeg(camp, biz):
    """Instagram takes JPEG only; the bundled fonts keep Devanagari shaped the same as in the browser."""
    import io
    import resvg_py
    from PIL import Image
    png = resvg_py.svg_to_bytes(svg_string=creative_svg(camp, biz), font_dirs=[FONTS], skip_system_fonts=True)
    out = io.BytesIO()
    Image.open(io.BytesIO(png)).convert("RGB").save(out, "JPEG", quality=92)
    return out.getvalue()
