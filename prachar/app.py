import html
import logging
import re
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import quote

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import db, engine, whatsapp

logging.basicConfig(level=logging.INFO)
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


def _biz_or_404(bid):
    biz = db.business(bid)
    if not biz:
        raise HTTPException(404, "business not found")
    return biz


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.post("/api/businesses")
def upsert_business(b: BusinessIn):
    existing = db.business_by_phone(b.phone)
    fields = b.model_dump()
    if existing:
        db.run("UPDATE businesses SET name=?, category=?, city=?, lang=?, color1=?, color2=?, avg_ticket=?, "
               "baseline_enquiries=? WHERE id=?", b.name, b.category, b.city, b.lang, b.color1, b.color2,
               b.avg_ticket, b.baseline_enquiries, existing["id"])
        return db.business(existing["id"])
    bid = db.run(f"INSERT INTO businesses ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
                 *fields.values())
    return db.business(bid)


@app.get("/api/businesses/{bid}")
def get_business(bid: int):
    return _biz_or_404(bid)


@app.post("/api/businesses/{bid}/messages")
def post_message(bid: int, m: MessageIn):
    return {"cards": engine.handle(_biz_or_404(bid), message=m.text, button=m.button)}


@app.get("/creative/{cid}.svg")
def creative(cid: int):
    camp = db.campaign(cid)
    if not camp:
        raise HTTPException(404)
    return Response(engine.creative_svg(camp, db.business(camp["business_id"])), media_type="image/svg+xml")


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
<link rel="stylesheet" href="/static/style.css"></head>
<body class="landing"><main>
<img src="/creative/{camp['id']}.svg" alt="{e(camp['data']['post']['headline'])}">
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
    if not whatsapp.enabled() or not whatsapp.signature_ok(body, request.headers.get("x-hub-signature-256")):
        raise HTTPException(403)
    tasks.add_task(whatsapp.process, await request.json())
    return {"ok": True}
