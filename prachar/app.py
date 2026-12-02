import hmac
import html
import logging
import re
import secrets
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import quote

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import brain, db, engine, whatsapp

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("prachar.app")
STATIC = Path(__file__).parent.parent / "static"
app = FastAPI(title="PracharAI")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
db.init()

Category = Literal["salon", "clinic", "coaching", "cafe", "retail", "gym"]
HEX = r"^#[0-9a-fA-F]{6}$"


def norm_phone(v: str) -> str:
    digits = re.sub(r"\D", "", v)
    return "91" + digits if len(digits) == 10 else digits


class BusinessIn(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    category: Category
    city: str = Field(min_length=2, max_length=40)
    phone: str
    lang: Literal["hi", "en"] = "hi"
    color1: str = Field("#0f5c55", pattern=HEX)
    color2: str = Field("#d98a12", pattern=HEX)
    avg_ticket: int = Field(500, ge=0, le=1_000_000)
    baseline_enquiries: int = Field(0, ge=0, le=100_000)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v):
        v = norm_phone(v)
        if not 11 <= len(v) <= 15:
            raise ValueError("enter a mobile number with country code, e.g. +91 98xxxxxxxx")
        return v


class MessageIn(BaseModel):
    text: Optional[str] = Field(None, max_length=2000)
    button: Optional[str] = Field(None, max_length=40)


PRIVATE = ("token", "state")


def public(biz):
    return {k: v for k, v in biz.items() if k not in PRIVATE}


def _authorized(bid, token):
    """The web chat has no login; each business holds a secret key issued at sign-up."""
    biz = db.business(bid)
    if not biz or not token or not hmac.compare_digest(biz["token"], token):
        raise HTTPException(404, "business not found")
    return biz


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.post("/api/businesses")
def create_business(b: BusinessIn, tasks: BackgroundTasks):
    # ponytail: no phone verification yet; add a WhatsApp OTP before real owners sign up on the web
    if db.business_by_phone(b.phone):
        raise HTTPException(409, "this WhatsApp number is already registered")
    fields = {**b.model_dump(), "token": secrets.token_urlsafe(24)}
    bid = db.run(f"INSERT INTO businesses ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                 *fields.values())
    tasks.add_task(brain.trends, fields, b.lang)  # warm the trend search while the owner types their first offer
    return {**public(db.business(bid)), "token": fields["token"]}  # the only time the key is returned


@app.get("/api/businesses/{bid}")
def get_business(bid: int, x_business_key: Optional[str] = Header(None)):
    return public(_authorized(bid, x_business_key))


@app.post("/api/businesses/{bid}/messages")
def post_message(bid: int, m: MessageIn, x_business_key: Optional[str] = Header(None)):
    return {"cards": engine.handle(_authorized(bid, x_business_key), message=m.text, button=m.button)}


@app.get("/creative/{cid}.svg")
def creative(cid: int):
    camp = db.campaign(cid)
    if not camp:
        raise HTTPException(404)
    return Response(engine.creative_svg(camp, db.business(camp["business_id"])), media_type="image/svg+xml")


@app.get("/creative/{cid}.jpg")
def creative_jpg(cid: int):
    camp = db.campaign(cid)
    if not camp:
        raise HTTPException(404)
    return Response(engine.creative_jpeg(camp, db.business(camp["business_id"])), media_type="image/jpeg")


PRIVACY = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PracharAI privacy policy</title>
<link rel="stylesheet" href="/static/style.css"></head><body><main style="max-width:680px;margin:auto">
<h1>Privacy policy</h1><p class="muted">PracharAI demo · updated 3 December 2026</p>
<h2>What we collect</h2>
<p>When a business owner uses PracharAI on the web or WhatsApp we store: the business name, type and city, the phone number
it was registered with, the briefs and replies sent in the chat (voice notes are transcribed to text), photos the owner
sends for their posts, the campaigns
generated, and counts of coupon link clicks and redemptions. We do not collect data about the owner's customers.</p>
<h2>How it is used</h2>
<p>Only to create and publish marketing posts for that business. Messages are processed by Anthropic (Claude) to write
the posts and by Meta (WhatsApp, Facebook, Instagram) and Google to deliver and publish them. We do not sell or share
data with anyone else, and we do not use it for advertising.</p>
<h2>How long it is kept</h2>
<p>This is a demo. Data lives on the demo server only and is erased every time the demo is redeployed.</p>
<h2 id="delete">Delete your data</h2>
<p>Send <b>DELETE</b> to the PracharAI WhatsApp number from the phone number you registered with. Everything stored for
your business (details, chats, photos, campaigns and coupon counts) is erased at once and you get a confirmation message.
Posts already published to Facebook, Instagram or Google stay there; remove them from those apps.</p>
<p><a href="/">Back to PracharAI</a></p></main></body></html>"""


@app.get("/privacy", response_class=HTMLResponse)
def privacy():
    return PRIVACY


@app.get("/c/{code}", response_class=HTMLResponse)
def landing(code: str):
    camp = db.campaign_by_code(code.upper())
    if not camp or camp["status"] != "published":
        raise HTTPException(404, "offer not found")
    biz = db.business(camp["business_id"])
    db.run("INSERT INTO events (campaign_id, kind) VALUES (?, 'click')", camp["id"])
    hi = camp["lang"] == "hi"
    msg = (f"नमस्ते! मुझे {camp['code']} ऑफर चाहिए।" if hi else f"Hi! I'd like the {camp['code']} offer.")
    wa = f"https://wa.me/{biz['phone']}?text={quote(msg)}"
    e = html.escape
    return f"""<!doctype html><html lang="{camp['lang']}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(biz['name'])}</title>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,600;12..96,800&family=Mukta:wght@400;600;800&display=swap">
<link rel="stylesheet" href="/static/style.css"></head>
<body class="landing"><main>
<div class="art">{engine.creative_svg(camp, biz)}</div>
<h1>{e(biz['name'])}</h1><p class="muted">{e(biz['city'])}</p>
<p>{e(camp['data']['post']['caption'])}</p>
<a class="btn primary" href="{e(wa)}">{'WhatsApp पर बात करें' if hi else 'Chat on WhatsApp'}</a>
<p class="muted">{'दुकान पर कूपन दिखाएँ' if hi else 'Show this coupon at the shop'}: <b>{e(camp['code'])}</b></p>
</main></body></html>"""


@app.get("/webhook", response_class=PlainTextResponse)
def wa_verify(request: Request):
    q = request.query_params
    if whatsapp.VERIFY_TOKEN and q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == whatsapp.VERIFY_TOKEN:
        return q.get("hub.challenge", "")
    raise HTTPException(403)


@app.post("/webhook")
async def wa_receive(request: Request, tasks: BackgroundTasks):
    body = await request.body()
    if not whatsapp.enabled():
        log.warning("webhook rejected: WA_TOKEN or WA_PHONE_NUMBER_ID not set")
        raise HTTPException(403)
    if not whatsapp.signature_ok(body, request.headers.get("x-hub-signature-256")):
        log.warning("webhook rejected: signature mismatch, check WA_APP_SECRET (secret set: %s)", bool(whatsapp.APP_SECRET))
        raise HTTPException(403)
    tasks.add_task(whatsapp.process, await request.json())
    return {"ok": True}
