"""Picks a playbook from similar businesses and turns an owner's brief into a campaign."""
import datetime
import json
import logging
import os
import time
from pathlib import Path
from typing import List, Literal, Optional

import anthropic
import httpx
from pydantic import BaseModel, Field

log = logging.getLogger("prachar.brain")

PLAYBOOKS = json.loads((Path(__file__).parent / "playbooks.json").read_text(encoding="utf-8"))
MODEL = os.getenv("PRACHAR_MODEL", "claude-opus-5-5")
EFFORT = os.getenv("PRACHAR_EFFORT", "low")  # owners wait on WhatsApp; low effort keeps a brief under ~10 s
SEASONS = {10: "festive", 11: "festive", 12: "winter", 1: "winter", 2: "winter",
           3: "summer", 4: "summer", 5: "summer"}  # Jun–Sep fall through to monsoon


def season(today=None):
    return SEASONS.get((today or datetime.date.today()).month, "monsoon")


def playbooks_for(category):
    return [p for p in PLAYBOOKS if p["category"] == category] or [p for p in PLAYBOOKS if p["category"] == "retail"]


def match_playbook(category, today=None, key=None):
    """The playbook Claude picked by key, else the one for the calendar season, else the year-round one."""
    rows = playbooks_for(category)
    by = {p["season"]: p for p in rows}
    return by.get(key) or by.get(season(today)) or by["any"]


def detect_lang(text, default):
    if any("ऀ" <= ch <= "ॿ" for ch in text):
        return "hi"
    return default if default in ("hi", "en") else "en"


class PlanItem(BaseModel):
    day: str
    action: str


class Post(BaseModel):
    layout: Literal["offer", "list", "before_after"] = Field(
        description="offer: the price or discount as a big sticker; list: a saveable list (tips, what is included, or a price menu); "
                    "before_after: a transformation contrast")
    style_note: str = Field(description="Under 12 words: the viral format this post follows")
    points: List[str] = Field(
        description="list: 3-4 rows, each under 26 characters; before_after: exactly 2 rows, the before state then the after "
                    "state, each under 30 characters; offer: empty")
    headline: str = Field(description="2-4 words, at most 24 characters, for the top of the creative")
    offer_big: str = Field(description="The offer in at most 10 characters, shown very large, e.g. a percentage or FREE")
    offer_sub: str = Field(description="At most 45 characters: what the offer is on and until when")
    caption: str = Field(description="Social media caption under 300 characters")


class Signup(BaseModel):
    name: Optional[str] = Field(description="The business name, if the message gives it")
    category: Optional[Literal["salon", "clinic", "coaching", "cafe", "retail", "gym"]] = Field(
        description="The closest business type, if the message says what the business does; shops of any kind are retail")
    city: Optional[str] = Field(description="The city or town, if the message gives it")


def signup_details(message):
    """Reads business name, type and city from an owner's free-form WhatsApp message."""
    client = _client()
    if not client:
        return None
    try:
        resp = client.messages.parse(
            model=MODEL, max_tokens=2000, output_format=Signup, output_config={"effort": "low"},
            system="Extract the small business's details from the owner's message. Leave a field empty when the message does not give it.",
            messages=[{"role": "user", "content": message}])
        return resp.parsed_output.model_dump() if resp.parsed_output else None
    except (anthropic.APIError, ValueError) as e:
        log.warning("signup extraction failed: %s", e)
        return None


class Trend(BaseModel):
    format: str = Field(description="The post format that is working, e.g. a reel style or offer layout, under 12 words")
    hook: str = Field(description="The opening line or visual hook pattern, in your own words, under 15 words")
    url: str = Field(description="URL of a search result that shows this trend")


class Trends(BaseModel):
    items: List[Trend] = Field(description="3 to 5 trends")
    hashtags: List[str] = Field(description="Up to 5 hashtags that are trending for this kind of business")


TRENDS_SYSTEM = """You research what is going viral on social media for small local businesses in India.
Search the web for Instagram posts and reels, Facebook posts and Google Business offers by {category} businesses in India about the owner's topic that are getting unusually high engagement in the last few weeks, favouring {city} and the current season ({season}) and any festival coming up.
Report the patterns behind them: the format, including how a static post is laid out, and the hook. Write in {language}, in your own words, about the pattern itself; other businesses' names, captions and people stay out of it. Give each trend the URL of a search result that shows it.
"""
TRENDS_TTL = 12 * 3600
_trends_cache = {}  # ponytail: per-process cache, lost on restart; a DB table if several workers run


def trends(business, lang, topic):
    """What is going viral right now for this topic (the owner's brief), or None if search is off or fails."""
    client = _client()
    if not client:
        return None
    key = (business["category"], business["city"].lower(), lang, topic.strip().lower())
    hit = _trends_cache.get(key)
    if hit and time.time() - hit[0] < TRENDS_TTL:
        return hit[1]
    system = TRENDS_SYSTEM.format(category=business["category"], city=business["city"], season=season(),
                                  language="Hindi (Devanagari)" if lang == "hi" else "English")
    messages = [{"role": "user", "content": f"Owner's topic: {topic}"}]
    tools = [{"type": "web_search_20260209", "name": "web_search", "max_uses": 4,
              "user_location": {"type": "approximate", "country": "IN", "city": business["city"]}}]
    try:
        for _ in range(3):  # the server pauses long search turns; resending the assistant turn resumes it
            resp = client.with_options(timeout=90).messages.parse(
                model=MODEL, max_tokens=16000, system=system, messages=messages, tools=tools,
                output_format=Trends, output_config={"effort": EFFORT})
            if resp.stop_reason != "pause_turn":
                break
            messages = messages[:1] + [{"role": "assistant", "content": resp.content}]
        if resp.parsed_output is None:
            raise ValueError(f"no trends returned (stop_reason={resp.stop_reason})")
        found = resp.parsed_output.model_dump()
    except (anthropic.APIError, ValueError) as e:
        log.warning("trend search failed: %s", e)
        return None
    _trends_cache[key] = (time.time(), found)
    return found


class Campaign(BaseModel):
    playbook: str = Field(description="Key of the playbook that fits the brief best")
    understood: str = Field(description="One sentence restating the owner's brief")
    insights: List[str] = Field(description="Exactly 3 insights restated from the playbook evidence, each under 15 words")
    plan: List[PlanItem] = Field(description="5 plan items for this week, each action under 12 words")
    post: Post
    compliance: List[str] = Field(description="1-3 short lines on what you checked or changed so the post is honest")


SYSTEM = """You are PracharAI, a marketing manager for small local businesses in India. Owners talk to you on WhatsApp with short voice notes or texts.

Turn the owner's brief into this week's campaign:
- Write every field in {language}. For Hindi use Devanagari script and simple everyday words; keep brand names and platform names (Instagram, Google, WhatsApp) in English.
- Choose the playbook whose occasion fits the brief best: an occasion the owner names (a festival, exams, monsoon) outranks today's season, and "any" suits briefs with no occasion. Put its key in `playbook`.
- Ground the insights and plan in the chosen playbook's evidence. Restate its numbers as given and add no statistics of your own.
- When `trending_now` is present, build the post on the viral format and hook that best fit the brief: choose the `layout` closest to that format, and let the headline, points and caption's opening follow its pattern in original wording; `style_note` names the format. Without it, use the offer layout.
- A before_after post describes what the service does, never a promised result for this customer. One plan item makes the trending format (for example the reel). One insight names what is trending now; the other two come from the playbook.
- The plan uses short weekday names in {language} and covers Instagram, Facebook, Google Business Profile and WhatsApp.
- The caption mentions the business name, includes the coupon code {code} and ends with a clear call to book or visit on WhatsApp. Emojis are welcome in moderation.
- Keep every claim honest and checkable: discounts as the owner stated them, no guaranteed results, no cure or outcome promises for health, education or fitness, and no invented testimonials. Record what you checked or changed in `compliance`.
"""


def _client():
    return anthropic.Anthropic() if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN") else None


def generate(business, brief, lang, code, previous=None, feedback=None, trending=None):
    """Returns (campaign dict, playbook used). Uses Claude when a key is set, otherwise a template."""
    client = _client()
    if client:
        try:
            data = _generate_claude(client, business, brief, lang, code, previous, feedback, trending)
            return data, match_playbook(business["category"], key=data["playbook"])
        except (anthropic.APIError, ValueError) as e:  # ValueError covers refusals and schema mismatches
            log.warning("Claude call failed, using template: %s", e)
    playbook = match_playbook(business["category"])
    return _generate_template(business, brief, lang, code, playbook, feedback), playbook


def _generate_claude(client, business, brief, lang, code, previous, feedback, trending):
    language = "Hindi" if lang == "hi" else "English"
    context = {
        "business": {k: business[k] for k in ("name", "category", "city")},
        "season": season(),
        "playbooks": {p["season"]: {"peers": p["peers"]["en"], "insights": p["insights"]["en"], "plan": p["plan"]["en"]}
                      for p in playbooks_for(business["category"])},
        "owner_brief": brief,
    }
    if trending:
        context["trending_now"] = trending
    if previous:
        context["previous_post"] = previous["post"]
        context["owner_requested_change"] = feedback
    resp = client.messages.parse(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM.format(language=language, code=code),
        messages=[{"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
        output_format=Campaign,
        output_config={"effort": EFFORT},
    )
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        raise ValueError(f"no campaign returned (stop_reason={resp.stop_reason})")
    return resp.parsed_output.model_dump()


def _generate_template(business, brief, lang, code, playbook, feedback):
    hi = lang == "hi"
    text = feedback or brief
    return {
        "understood": text,
        "insights": playbook["insights"][lang],
        "plan": [{"day": d, "action": a} for d, a in playbook["plan"][lang]],
        "post": {
            "layout": "offer", "style_note": "", "points": [],
            "headline": business["name"],
            "offer_big": "ऑफर" if hi else "OFFER",
            "offer_sub": text[:60],
            "caption": (f"{business['name']}, {business['city']}: {text} कूपन {code} दिखाएँ। बुकिंग के लिए WhatsApp करें 👇" if hi
                        else f"{business['name']}, {business['city']}: {text} Show coupon {code}. Message us on WhatsApp to book 👇"),
        },
        "compliance": ["डेमो मोड: पोस्ट टेम्पलेट से बनी है, AI जाँच बंद है।" if hi
                       else "Demo mode: post built from a template; AI checks are off."],
    }


def transcribe(audio: bytes, mime: str) -> str:
    """Speech-to-text for WhatsApp voice notes via any Whisper-compatible endpoint."""
    key = os.getenv("STT_API_KEY")
    if not key:
        return ""
    r = httpx.post(
        os.getenv("STT_URL", "https://api.openai.com/v1/audio/transcriptions"),
        headers={"Authorization": f"Bearer {key}"},
        data={"model": os.getenv("STT_MODEL", "whisper-1")},
        files={"file": ("voice.ogg", audio, mime)},
        timeout=60,
    )
    r.raise_for_status()
    return r.json().get("text", "").strip()
