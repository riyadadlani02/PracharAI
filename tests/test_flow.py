"""End-to-end loop in demo mode (no API keys): onboard, brief, change, approve, customer visit, redeem, report."""
import os
import tempfile

os.environ["PRACHAR_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ.pop("ANTHROPIC_API_KEY", None)

from fastapi.testclient import TestClient  # noqa: E402

from prachar.app import app  # noqa: E402


def test_full_loop():
    c = TestClient(app)
    biz = c.post("/api/businesses", json={"name": "Glow Studio", "category": "salon", "city": "Bhopal",
                                          "phone": "9000000001", "avg_ticket": 1200, "baseline_enquiries": 9}).json()
    assert biz["phone"] == "919000000001"
    h = {"X-Business-Key": biz["token"]}
    say = lambda **b: c.post(f"/api/businesses/{biz['id']}/messages", json=b, headers=h).json()["cards"]

    # another person can't read or drive this business, or re-register its number
    assert c.get(f"/api/businesses/{biz['id']}").status_code == 404
    assert c.post(f"/api/businesses/{biz['id']}/messages", json={"text": "hi"}, headers={"X-Business-Key": "x"}).status_code == 404
    assert c.post("/api/businesses", json={"name": "Evil", "category": "salon", "city": "Indore", "phone": "9000000001"}).status_code == 409
    assert "token" not in c.get(f"/api/businesses/{biz['id']}", headers=h).json()

    cards = say(text="दिवाली ऑफर, फेशियल पर 20% छूट")
    assert [x["type"] for x in cards] == ["text", "insights", "plan", "post"]
    post = cards[-1]
    assert c.get(post["image"]).headers["content-type"].startswith("image/svg")

    assert say(button=f"change:{post['campaign_id']}")[0]["type"] == "text"
    revised = say(text="30% कर दो")
    assert revised[0]["type"] == "post" and revised[0]["campaign_id"] == post["campaign_id"]

    pub = say(button=f"approve:{post['campaign_id']}")[0]
    assert pub["type"] == "published"
    assert [ch["name"] for ch in pub["channels"]][-1] == "WhatsApp Status"
    assert c.get(post["image"].replace(".svg", ".jpg")).content[:2] == b"\xff\xd8"  # Instagram needs a real JPEG
    code = pub["code"]
    assert c.get(f"/c/{code}").status_code == 200  # customer visit = enquiry
    assert code in say(text=code.lower())[0]["text"]  # shop records a redemption

    rep = say(text="report")[0]
    assert [m["value"] for m in rep["metrics"]] == [1, 1]
    assert rep["sales"] == "₹1,200"

    assert c.post("/webhook", content=b"{}").status_code == 403  # unsigned webhook rejected
