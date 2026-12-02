"""Posts an approved campaign to the demo Facebook Page, Instagram account and Google Business Profile.

Each channel goes live once its env vars are set; until then it is reported as simulated.
"""
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

log = logging.getLogger("prachar.channels")
GRAPH = "https://graph.facebook.com/v21.0"
env = os.getenv
# ponytail: one shared demo account per channel; per-business Meta/Google OAuth when real owners connect their own
LIVE_PHONES = {p.strip() for p in env("LIVE_POST_PHONES", "").split(",") if p.strip()}


def _graph(path, **data):
    r = httpx.post(f"{GRAPH}/{path}", data={**data, "access_token": env("FB_PAGE_TOKEN")}, timeout=60)
    if r.is_error:
        raise RuntimeError(r.json().get("error", {}).get("message", r.text)[:160])
    return r.json()


def facebook(image_url, caption, link):
    res = _graph(f"{env('FB_PAGE_ID')}/photos", url=image_url, caption=f"{caption}\n{link}")
    return f"https://www.facebook.com/{res.get('post_id') or res['id']}"


def instagram(image_url, caption, link):
    ig = env("IG_USER_ID")
    container = _graph(f"{ig}/media", image_url=image_url, caption=caption)["id"]
    for attempt in range(5):  # the container is ready within seconds for a single image
        try:
            media = _graph(f"{ig}/media_publish", creation_id=container)["id"]
            break
        except RuntimeError:
            if attempt == 4:
                raise
            time.sleep(2)
    r = httpx.get(f"{GRAPH}/{media}", params={"fields": "permalink", "access_token": env("FB_PAGE_TOKEN")}, timeout=30)
    return r.json().get("permalink", "https://www.instagram.com/")


def google(image_url, caption, link, lang):
    token = httpx.post("https://oauth2.googleapis.com/token", data={
        "client_id": env("GOOGLE_CLIENT_ID"), "client_secret": env("GOOGLE_CLIENT_SECRET"),
        "refresh_token": env("GOOGLE_REFRESH_TOKEN"), "grant_type": "refresh_token"}, timeout=30).json()["access_token"]
    r = httpx.post(
        f"https://mybusiness.googleapis.com/v4/accounts/{env('GBP_ACCOUNT_ID')}/locations/{env('GBP_LOCATION_ID')}/localPosts",
        headers={"Authorization": f"Bearer {token}"}, timeout=60,
        json={"languageCode": lang, "summary": caption[:1500], "topicType": "STANDARD",
              "media": [{"mediaFormat": "PHOTO", "sourceUrl": image_url}],
              "callToAction": {"actionType": "LEARN_MORE", "url": link}})
    if r.is_error:
        raise RuntimeError(r.json().get("error", {}).get("message", r.text)[:160])
    return r.json().get("searchUrl", "https://business.google.com/")


CHANNELS = [  # name, env vars that switch it on, poster(image_url, caption, link, lang)
    ("Instagram", ("FB_PAGE_TOKEN", "IG_USER_ID"), lambda i, c, l, lang: instagram(i, c, l)),
    ("Facebook", ("FB_PAGE_TOKEN", "FB_PAGE_ID"), lambda i, c, l, lang: facebook(i, c, l)),
    ("Google Business Profile", ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN",
                                 "GBP_ACCOUNT_ID", "GBP_LOCATION_ID"), google),
]


def post_all(biz, image_url, caption, link, lang):
    """One {name, status: live|simulated|failed|manual, url?, error?} per channel, WhatsApp Status last."""
    allowed = biz["phone"] in LIVE_PHONES  # the demo site is public; only listed owners post to the real accounts

    def one(ch):
        name, needs, poster = ch
        if not (allowed and all(env(k) for k in needs)):
            return {"name": name, "status": "simulated"}
        try:
            return {"name": name, "status": "live", "url": poster(image_url, caption, link, lang)}
        except Exception as e:  # one channel failing must not block the others
            log.warning("%s post failed: %s", name, e)
            return {"name": name, "status": "failed", "error": str(e)}

    with ThreadPoolExecutor(len(CHANNELS)) as pool:
        results = list(pool.map(one, CHANNELS))
    # WhatsApp has no API for posting a Status; the owner saves the image and posts it from their phone
    return results + [{"name": "WhatsApp Status", "status": "manual", "url": image_url}]
