# PracharAI

An AI marketing manager for small local businesses in India: salons, clinics, coaching centres, cafés, shops and gyms. The owner sends a voice note or a message in Hindi or English. PracharAI checks what worked for similar businesses, plans the week, writes the post and waits for a one-tap approval. Then it tracks real results (enquiries, coupon use and estimated sales in rupees), not likes.

## What works today

| Step | What happens | Where |
|---|---|---|
| Voice or text brief | Web chat uses the browser's speech recognition (`hi-IN` / `en-IN`). WhatsApp voice notes go through any Whisper-compatible speech-to-text API. | `static/app.js`, `prachar/brain.py` |
| Playbook from similar businesses | Picks the playbook for the business type and season (festive, winter, summer, monsoon). | `prachar/playbooks.json` |
| Weekly plan and post | Claude writes the plan, caption and creative text in the owner's language, grounded in the playbook, with an honesty check (no guaranteed results, no health or exam promises). | `prachar/brain.py` |
| Creative | A 1080×1080 post in the shop's colours with the coupon code. | `engine.creative_svg` |
| Approve or change | One tap to publish; "Change" takes a spoken or typed correction and rewrites the post. | `prachar/engine.py` |
| Results in rupees | Every campaign gets a coupon code and a customer link (`/c/CODE`) that opens a chat with the shop on WhatsApp. Visits count as enquiries. The owner types the coupon code when a customer uses it. The weekly report compares against the baseline the owner gave at sign-up. | `/c/{code}`, `engine.report` |
| WhatsApp | The same conversation over the WhatsApp Business Cloud API, with reply buttons for Approve / Change / Report. Webhook calls are verified with the app secret signature. | `prachar/whatsapp.py` |

**Not live yet:** posting to Instagram, Facebook and Google Business Profile is simulated until Meta and Google API access is approved; the app marks the campaign as published and says so in the message. Missed-call tracking is not built. The playbook figures in `playbooks.json` are sample seed data, to be replaced with pilot results.

## Run it

Needs Python 3.10+.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # add ANTHROPIC_API_KEY for AI-written campaigns
uvicorn prachar.app:app --env-file .env --reload
```

Open http://localhost:8000, tap **Fill a sample salon**, then say or type an offer, for example `दिवाली ऑफर, फेशियल पर 20% छूट`.

Without `ANTHROPIC_API_KEY` the app runs in **demo mode**: the full loop works, but posts come from a template instead of Claude.

### Deploy

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/riyadadlani02/PracharAI)

Render builds the Dockerfile and sets the public URL for customer links automatically. Paste an `ANTHROPIC_API_KEY` when asked, or leave it blank for demo mode. On the free plan the app sleeps after 15 idle minutes (the first visit then takes about a minute) and the SQLite data resets on each redeploy.

Or with Docker:

```bash
docker build -t pracharai . && docker run -p 8000:8000 --env-file .env pracharai
```

## Connect WhatsApp

1. Create a Meta developer app with the WhatsApp product and get a test number.
2. Fill `WA_TOKEN`, `WA_PHONE_NUMBER_ID`, `WA_APP_SECRET`, and choose any `WA_VERIFY_TOKEN`.
3. Deploy somewhere public (set `PUBLIC_BASE_URL` to that URL) and set the webhook URL to `https://<your-host>/webhook` with the same verify token. Subscribe to `messages`.
4. A new number signs up in the chat: PracharAI asks for the shop's name, type and city (one message or voice note is enough), then asks for this week's offer. Without an `ANTHROPIC_API_KEY` it sends a web sign-up link instead.

Each post arrives as the image with its caption and Approve / Change buttons. Owners forward that image to their WhatsApp Status, since WhatsApp has no API for posting a Status.

## Post to real accounts

Approved posts go to a demo Instagram, Facebook Page and Google Business Profile once their keys are set (see `.env.example`). Channels without keys show as demo. The public demo is open to anyone, so only owners whose WhatsApp number is in `LIVE_POST_PHONES` post for real.

- **Facebook + Instagram:** a Facebook Page, an Instagram professional account linked to it, and a Meta developer app with `pages_manage_posts`, `instagram_basic` and `instagram_content_publish`. In development mode the app posts for its own admins without App Review. Set `FB_PAGE_ID`, `IG_USER_ID` and a long-lived Page token as `FB_PAGE_TOKEN`.
- **Google Business Profile:** a verified profile and Business Profile API access (Google approves it by form). Set the OAuth client, a refresh token with the `business.manage` scope, `GBP_ACCOUNT_ID` and `GBP_LOCATION_ID`.
- **WhatsApp Status:** WhatsApp has no API for posting a Status, so the owner gets the image to save and post from their phone.

Instagram fetches the image from `/creative/<id>.jpg`, so live posting needs the public deploy, not localhost.

## Test

```bash
pytest -q
```

`tests/test_flow.py` runs the whole owner loop in demo mode: sign-up, brief, change, approve, customer visit, coupon redemption, report, and rejection of unsigned webhooks.

## Layout

```
prachar/app.py        HTTP routes: web API, creative images, customer links, WhatsApp webhook
prachar/engine.py     the conversation: one message in, reply cards out (shared by web and WhatsApp)
prachar/brain.py      playbook matching, Claude campaign generation, speech-to-text
prachar/whatsapp.py   WhatsApp Cloud API in/out
prachar/db.py         SQLite: businesses, campaigns, events
static/               web chat
```

Sign-up issues each business a secret key, which the web chat keeps in the browser and sends with every request. The phone number is not verified yet (a WhatsApp OTP is the next step), so treat a public deployment as a demo. On WhatsApp the owner is identified by their phone number. Post images and customer links are public by design.
