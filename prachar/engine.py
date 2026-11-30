"""Channel-agnostic conversation: one owner message in, a list of reply cards out.

The web chat and the WhatsApp webhook both call `handle` and render the cards their own way.
"""
import json
import os
import random
import re
from xml.sax.saxutils import escape

from . import brain, db

BASE_URL = (os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or "http://localhost:8000").rstrip("/")
CHANNELS = ["Instagram", "Facebook", "Google Business Profile", "WhatsApp Status"]

T = {
    "hi": {
        "heard": "सुना", "insights": "आपके जैसे बिज़नेस में क्या चला", "plan": "इस हफ़्ते का प्लान",
        "ready": "आपकी पोस्ट तैयार है", "approve": "✅ मंज़ूर", "change": "✏️ बदलाव", "report": "📈 रिपोर्ट",
        "change_ask": "क्या बदलना है? बोलकर या लिखकर बताइए।",
        "live": "पोस्ट लाइव हो गई", "track": "ग्राहकों के लिए लिंक", "coupon": "कूपन",
        "sim": "डेमो: चैनल पर पोस्टिंग Meta/Google की मंज़ूरी के बाद असली होगी।",
        "redeemed": "✅ कूपन {code} दर्ज हो गया। इस हफ़्ते अब तक {n} बार इस्तेमाल हुआ।",
        "already": "यह पोस्ट पहले ही लाइव है।", "empty": "एक छोटा वॉइस नोट या मैसेज भेजिए, जैसे आपका ऑफर क्या है।",
        "rep": "हफ़्ते की रिपोर्ट", "enq": "पूछताछ (लिंक क्लिक)", "red": "कूपन इस्तेमाल", "sales": "अनुमानित बिक्री",
        "base": "शुरुआत से पहले: {n} पूछताछ/हफ़्ता", "none": "इस हफ़्ते अभी कोई लाइव पोस्ट नहीं है। अपना ऑफर बताइए!",
        "per": "{n} कूपन × औसत बिल ₹{t}",
    },
    "en": {
        "heard": "Heard", "insights": "What worked for businesses like yours", "plan": "This week's plan",
        "ready": "Your post is ready", "approve": "✅ Approve", "change": "✏️ Change", "report": "📈 Report",
        "change_ask": "What should I change? Send a voice note or type it.",
        "live": "Your post is live", "track": "Link for customers", "coupon": "Coupon",
        "sim": "Demo: channel posting goes live once Meta/Google API access is approved.",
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
    pb = brain.match_playbook(biz["category"])
    code = previous["code"] if previous else _new_code(biz["name"])
    data = brain.generate(biz, brief, lang, code, pb, previous=previous and previous["data"], feedback=feedback)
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
    # ponytail: channel posting is simulated; swap in Meta Graph / Google Business Profile calls once API access is approved
    db.run("UPDATE campaigns SET status = 'published', published_at = datetime('now') WHERE id = ?", cid)
    return [{"type": "published", "title": s["live"], "channels": CHANNELS, "note": s["sim"],
             "link": f"{BASE_URL}/c/{camp['code']}", "link_label": s["track"], "code": camp["code"],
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


def creative_svg(camp, biz):
    p = camp["data"]["post"]
    e = lambda v: escape(str(v))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 1080" width="1080" height="1080">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{e(biz['color1'])}"/><stop offset="1" stop-color="{e(biz['color2'])}"/></linearGradient></defs>
<rect width="1080" height="1080" fill="url(#g)"/>
<circle cx="980" cy="1000" r="420" fill="#ffffff" fill-opacity="0.12"/>
<g font-family="Mukta, 'Noto Sans Devanagari', 'Bricolage Grotesque', sans-serif" fill="#ffffff">
<text x="80" y="130" font-size="36" font-weight="600" letter-spacing="4">{e(biz['name'].upper())} · {e(biz['city'].upper())}</text>
<text x="80" y="220" font-size="64" font-weight="800">{e(p['headline'])}</text>
<text x="80" y="640" font-size="190" font-weight="800">{e(p['offer_big'])}</text>
<text x="80" y="730" font-size="48">{e(p['offer_sub'])}</text>
<rect x="80" y="880" width="{80 + 34 * len(camp['code'])}" height="96" rx="16" fill="#ffffff"/>
<text x="120" y="945" font-size="52" font-weight="800" fill="#111111" letter-spacing="4">{e(camp['code'])}</text>
</g></svg>"""
