"""Channel-agnostic conversation: one owner message in, a list of reply cards out.

The web chat and the WhatsApp webhook both call `handle` and render the cards their own way.
"""
import base64
import json
import math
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
        "searching": "🔎 “{brief}” पर अभी कौन सी पोस्ट वायरल हैं, देख रहा हूँ… लगभग आधा मिनट।",
        "photo": "📸 फ़ोटो मिल गई! अब इस हफ़्ते का ऑफर बताइए, पोस्ट इसी फ़ोटो के साथ बनेगी।",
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
        "searching": "🔎 Looking up which posts are going viral for “{brief}” right now… about half a minute.",
        "photo": "📸 Got your photo! Now tell me this week's offer and I'll build the post around it.",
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


def handle(biz, message=None, button=None, notify=None):
    """notify(card) gets a progress card before the slow viral-post search, for channels that can show one."""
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

    return draft(biz, msg, lang, notify=notify)


def draft(biz, brief, lang, previous=None, feedback=None, notify=None):
    code = previous["code"] if previous else _new_code(biz["name"])
    if notify and not previous:
        notify(text(T[lang]["searching"].format(brief=brief if len(brief) <= 60 else brief[:57] + "…")))
    trending = brain.trends(biz, lang, brief)
    data, pb = brain.generate(biz, brief, lang, code, previous=previous and previous["data"], feedback=feedback,
                              trending=trending)
    data["photo"] = db.latest_photo(biz["id"])
    if previous:
        db.run("UPDATE campaigns SET data = ?, lang = ? WHERE id = ?", json.dumps(data, ensure_ascii=False), lang, previous["id"])
        cid = previous["id"]
    else:
        cid = db.run("INSERT INTO campaigns (business_id, brief, lang, code, data) VALUES (?, ?, ?, ?, ?)",
                     biz["id"], brief, lang, code, json.dumps(data, ensure_ascii=False))
    s = T[lang]
    post = _post_card(cid, data, lang)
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


def _post_card(cid, data, lang):
    s = T[lang]
    return {  # ?p= changes with the photo so WhatsApp does not reuse its cached copy of the image
        "type": "post", "campaign_id": cid, "title": s["ready"], "image": f"/creative/{cid}.svg?p={data.get('photo') or 0}",
        "caption": data["post"]["caption"], "style": data["post"].get("style_note", ""),
        "channels": CHANNELS, "checks": data["compliance"],
        "buttons": [{"id": f"approve:{cid}", "title": s["approve"]}, {"id": f"change:{cid}", "title": s["change"]}],
    }


def add_photo(biz, raw, caption="", notify=None):
    """An owner's photo goes into their next posts; with no caption it also redraws the draft waiting for approval."""
    import io
    from PIL import Image, ImageOps
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    out = io.BytesIO()
    ImageOps.fit(img, (1080, 560), centering=(0.5, 0.4)).save(out, "JPEG", quality=86)
    pid = db.run("INSERT INTO photos (business_id, jpeg) VALUES (?, ?)", biz["id"], out.getvalue())
    if caption.strip():
        return handle(biz, message=caption, notify=notify)
    camp = db.one("SELECT id FROM campaigns WHERE business_id = ? AND status = 'draft' ORDER BY id DESC LIMIT 1", biz["id"])
    if not camp:
        return [text(T[biz["lang"]]["photo"])]
    camp = db.campaign(camp["id"])
    camp["data"]["photo"] = pid
    db.run("UPDATE campaigns SET data = ? WHERE id = ?", json.dumps(camp["data"], ensure_ascii=False), camp["id"])
    return [_post_card(camp["id"], camp["data"], camp["lang"])]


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


# One palette per business type, picked for how that trade looks in India; festive months override all of them.
PALETTES = {  # bg, ink, seal, seal text, sticker shadow
    "salon": ("#f9d7d3", "#4a1030", "#b8235a", "#fff4ee", "#f2b134"),
    "cafe": ("#1f3b2d", "#fdf1dc", "#f6c453", "#1f3b2d", "#e8892b"),
    "coaching": ("#ffd43b", "#1a1f5c", "#1a1f5c", "#ffd43b", "#e63946"),
    "clinic": ("#dff1ec", "#0e3b43", "#12807a", "#ffffff", "#ff8a65"),
    "gym": ("#1736d6", "#ffffff", "#ff6a13", "#ffffff", "#ffe14d"),
    "retail": ("#5b1a7a", "#fff3e0", "#ff3d7f", "#ffffff", "#ffc93c"),
    "festive": ("#6e0f23", "#fff1d6", "#f5a623", "#4a0a17", "#ffd84d"),
}


def _dark(a, b):
    lum = lambda h: sum(int(h[i:i + 2], 16) * w for i, w in ((1, .299), (3, .587), (5, .114)))
    return a if lum(a) < lum(b) else b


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


def _seal(cx, cy, r, points=36):
    """Scalloped sticker outline, like the label on a mithai box."""
    pts = []
    for k in range(points * 2):
        a = math.pi * k / points
        rr = r if k % 2 == 0 else r * 0.93
        pts.append(f"{cx + rr * math.cos(a):.1f},{cy + rr * math.sin(a):.1f}")
    return "M" + "L".join(pts) + "Z"


def _toran(ink):
    """Marigold garland hung across the top for festive months."""
    out = [f'<path d="M-10 26 Q270 52 540 26 Q810 52 1090 26" stroke="{ink}" stroke-opacity="0.5" stroke-width="3" fill="none"/>']
    for i, x in enumerate(range(30, 1080, 56)):
        top = 26 + 13 * math.sin(math.pi * (x % 540) / 540)
        out.append(f'<ellipse cx="{x - 9}" cy="{top + 6:.0f}" rx="11" ry="5" fill="#2f7d32" transform="rotate(-30 {x - 9} {top + 6:.0f})"/>'
                   f'<ellipse cx="{x + 9}" cy="{top + 6:.0f}" rx="11" ry="5" fill="#3c9a3f" transform="rotate(30 {x + 9} {top + 6:.0f})"/>')
        for j in range((2, 3, 2, 4)[i % 4]):
            y = top + 22 + 24 * j
            out.append(f'<circle cx="{x}" cy="{y:.0f}" r="13" fill="{("#f5a623", "#ff7a1a")[(i + j) % 2]}"/>'
                       f'<circle cx="{x}" cy="{y:.0f}" r="5" fill="#c4560f"/>')
    return "".join(out)


def creative_svg(camp, biz):
    """1080×1080 post in the layout Claude picked from what is going viral, on the owner's photo when there is one.
    Fonts resolve from the page it is inlined into (Bricolage Grotesque + Mukta)."""
    p, hi, cid = camp["data"]["post"], camp["lang"] == "hi", camp["id"]
    e = lambda v: escape(str(v), {'"': "&quot;", "'": "&apos;"})  # values also land in attributes
    festive = brain.season() == "festive"
    bg, ink, seal, seal_ink, pop = PALETTES.get("festive" if festive else biz["category"], PALETTES["retail"])
    dark = _dark(bg, ink)
    top = 56 if festive else 0
    jpeg = camp["data"].get("photo") and db.photo(camp["data"]["photo"])
    href = jpeg and f"data:image/jpeg;base64,{base64.b64encode(jpeg).decode()}"
    points = [x for x in p.get("points") or [] if x.strip()]
    layout = p.get("layout", "offer")
    if (layout == "list" and not points) or (layout == "before_after" and len(points) < 2):
        layout = "offer"

    def offer_seal(sx, sy, sr, fill=seal, text=seal_ink, shadow=pop):
        big = _wrap(p["offer_big"], 7, 2)
        size = min(150 * sr // 205, int(sr * 1.5 / (0.6 * max(_vlen(l) for l in big))))
        y0 = sy - size * 0.92 * (len(big) - 1) / 2 + size * 0.34
        return (f'<g transform="rotate(-8 {sx} {sy})"><path d="{_seal(sx + 12, sy + 14, sr)}" fill="{shadow}"/>'
                f'<path d="{_seal(sx, sy, sr)}" fill="{fill}"/>'
                f'<circle cx="{sx}" cy="{sy}" r="{sr - sr // 6}" fill="none" stroke="{text}" stroke-opacity="0.55" stroke-width="3" stroke-dasharray="2 10" stroke-linecap="round"/>'
                + "".join(f'<text x="{sx}" y="{y0 + size * 0.92 * i:.0f}" text-anchor="middle" font-size="{size}" font-weight="800" letter-spacing="-3" fill="{text}">{e(l)}</text>'
                          for i, l in enumerate(big)) + "</g>")

    def lines(rows, x, y, size, step, **attrs):
        a = " ".join(f'{k.replace("_", "-")}="{v}"' for k, v in attrs.items())
        return "".join(f'<text x="{x}" y="{y + step * i:.0f}" font-size="{size}" {a}>{e(l)}</text>' for i, l in enumerate(rows))

    def name_on_colour():
        return (f'<text x="84" y="{136 + top}" font-size="36" font-weight="800">{e(biz["name"])}</text>'
                f'<text x="84" y="{180 + top}" font-size="28" font-weight="600" fill-opacity="0.72">{e(biz["city"])}</text>')

    def name_on_photo():
        y = 168 if festive else 60  # below the garland's longest strands
        return (f'<rect x="60" y="{y}" width="{min(760, 70 + 19 * _vlen(biz["name"] + biz["city"]))}" height="64" rx="32" fill="{bg}"/>'
                f'<text x="88" y="{y + 42}" font-size="30" font-weight="800">{e(biz["name"])}<tspan dx="14" font-weight="600" fill-opacity="0.72">{e(biz["city"])}</tspan></text>')

    def photo_band(h):
        return (f'<image href="{href}" x="0" y="0" width="1080" height="{h}" preserveAspectRatio="xMidYMid slice"/>'
                f'<rect y="{h}" width="1080" height="{1080 - h}" fill="{bg}"/>')

    def bullet(x, y, r):  # a small seal with a tick, the list's marker
        return (f'<path d="{_seal(x, y, r, 14)}" fill="{seal}"/>'
                f'<path d="M{x - r * .42:.0f} {y:.0f}l{r * .3:.0f} {r * .32:.0f}l{r * .55:.0f} -{r * .62:.0f}" stroke="{seal_ink}" stroke-width="{max(3, r // 6)}" fill="none" stroke-linecap="round" stroke-linejoin="round"/>')

    art = ""
    if layout == "offer" and href:  # photo 0–560, panel below; the seal sits on the seam
        head = _wrap(p["headline"], 15, 2)
        hy = 642 + 72 * (len(head) - 1)
        art = (photo_band(560) + name_on_photo() + offer_seal(850, 560, 160) +
               lines(head, 80, 642, 66, 72, font_weight=800, letter_spacing=-2) +
               lines(_wrap(p["offer_sub"], 28, 2), 84, hy + 66, 36, 44, font_weight=600))
    elif layout == "offer":  # type on colour: headline top left, seal bottom right
        head = _wrap(p["headline"], 17, 2)
        size = 92 if len(head) == 1 else 78
        hy = 300 + top + (size + 4) * (len(head) - 1)
        art = (name_on_colour() + offer_seal(815, 650, 205) +
               lines(head, 80, 300 + top, size, size + 4, font_weight=800, letter_spacing=-2) +
               lines(_wrap(p["offer_sub"], 20, 3), 84, hy + 96, 44, 54, font_weight=600))
    elif layout == "list":
        rows = [_wrap(x, 26, 1)[0] for x in points[:4]]
        if href:  # photo band on top, list in the panel, seal on the seam
            head = _wrap(p["headline"], 15, 2)
            ry = 480 + 68 * (len(head) - 1) + 78
            art = (photo_band(400) + name_on_photo() + offer_seal(880, 400, 130) +
                   lines(head, 80, 480, 62, 68, font_weight=800, letter_spacing=-2) +
                   "".join(bullet(104, ry + 60 * i - 12, 18) + lines([r], 140, ry + 60 * i, 36, 0, font_weight=600) for i, r in enumerate(rows)))
        else:
            head = _wrap(p["headline"], 18, 2)
            size = 84 if len(head) == 1 else 74
            ry = 300 + top + (size + 4) * (len(head) - 1) + 100
            sub_y = ry + 70 * len(rows) + 6
            art = (name_on_colour() + offer_seal(890, 700, 125) +
                   lines(head, 80, 300 + top, size, size + 4, font_weight=800, letter_spacing=-2) +
                   "".join(bullet(106, ry + 70 * i - 14, 22) + lines([r], 150, ry + 70 * i, 42, 0, font_weight=600) for i, r in enumerate(rows)) +
                   (lines(_wrap(p["offer_sub"], 30, 2 if sub_y < 800 else 1), 84, sub_y, 34, 42, font_weight=600, fill_opacity=0.75) if sub_y < 840 else ""))
    else:  # before_after: muted card for before, bright card (or the owner's photo) for after
        head = _wrap(p["headline"], 20, 2)
        sub_y = 290 + top + 80 * (len(head) - 1) + 62
        ct, cb = sub_y + 48, 836
        before, after = _wrap(points[0], 13, 3), _wrap(points[1], 13, 3)
        label = ("पहले", "बाद में") if hi else ("Before", "After")
        art = (name_on_colour() +
               lines(head, 80, 290 + top, 76, 80, font_weight=800, letter_spacing=-2) +
               lines(_wrap(p["offer_sub"], 40, 1), 84, sub_y, 36, 0, font_weight=600) +
               f'<rect x="84" y="{ct}" width="438" height="{cb - ct}" rx="28" fill="{ink}" fill-opacity="0.1"/>'
               f'<text x="120" y="{ct + 60}" font-size="32" font-weight="800" fill-opacity="0.6">{label[0]}</text>' +
               lines(before, 120, ct + 140, 46, 56, font_weight=600, fill_opacity=0.75))
        if href:
            art += (f'<clipPath id="ac{cid}"><rect x="558" y="{ct}" width="438" height="{cb - ct}" rx="28"/></clipPath>'
                    f'<linearGradient id="sc{cid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0.35" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity="0.75"/></linearGradient>'
                    f'<g clip-path="url(#ac{cid})"><image href="{href}" x="558" y="{ct}" width="438" height="{cb - ct}" preserveAspectRatio="xMidYMid slice"/>'
                    f'<rect x="558" y="{ct}" width="438" height="{cb - ct}" fill="url(#sc{cid})"/></g>'
                    f'<rect x="586" y="{ct + 26}" width="{40 + 20 * _vlen(label[1])}" height="52" rx="26" fill="{seal}"/>'
                    f'<text x="606" y="{ct + 62}" font-size="30" font-weight="800" fill="{seal_ink}">{label[1]}</text>' +
                    lines(after, 594, cb - 40 - 56 * (len(after) - 1), 46, 56, font_weight=800, fill="#ffffff"))
        else:
            art += (f'<rect x="558" y="{ct}" width="438" height="{cb - ct}" rx="28" fill="{seal}"/>'
                    f'<text x="594" y="{ct + 60}" font-size="32" font-weight="800" fill="{seal_ink}" fill-opacity="0.8">{label[1]}</text>' +
                    lines(after, 594, ct + 140, 46, 56, font_weight=800, fill=seal_ink))
        mid = (ct + cb) // 2
        art += (f'<circle cx="540" cy="{mid}" r="38" fill="{pop}"/>'
                f'<path d="M530 {mid - 16}l16 16l-16 16" stroke="{_dark(pop, "#1c1c1c")}" stroke-width="7" fill="none" stroke-linecap="round" stroke-linejoin="round"/>' +
                offer_seal(966, ct + 10, 108, fill=pop, text=_dark(pop, "#1c1c1c"), shadow=dark))

    code = camp["code"]
    font = "'Bricolage Grotesque','Mukta','Noto Sans Devanagari',system-ui,sans-serif"
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 1080" role="img" aria-label="{e(p['headline'])}">
<defs><mask id="tk{cid}"><rect x="84" y="868" width="540" height="128" rx="22" fill="#fff"/><circle cx="250" cy="868" r="16" fill="#000"/><circle cx="250" cy="996" r="16" fill="#000"/></mask></defs>
<rect width="1080" height="1080" fill="{bg}"/>
<g font-family="{font}" fill="{ink}">
{art}
{_toran(ink) if festive else ""}
<g mask="url(#tk{cid})"><rect x="84" y="868" width="540" height="128" rx="22" fill="#fffdf8"/><rect x="84" y="868" width="166" height="128" fill="{pop}"/></g>
<line x1="250" y1="890" x2="250" y2="974" stroke="{dark}" stroke-opacity="0.35" stroke-width="3" stroke-dasharray="8 8"/>
<text x="167" y="943" text-anchor="middle" font-size="30" font-weight="800" fill="{_dark(pop, '#1c1c1c')}">{"कूपन" if hi else "Coupon"}</text>
<text x="437" y="952" text-anchor="middle" font-size="{58 if len(code) <= 8 else 46}" font-weight="800" fill="{dark}" letter-spacing="4">{e(code)}</text>
<rect x="652" y="892" width="344" height="80" rx="40" fill="{ink}"/>
<text x="824" y="943" text-anchor="middle" font-size="30" font-weight="800" fill="{bg}">{"WhatsApp पर बुक करें" if hi else "Book on WhatsApp"}</text>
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
