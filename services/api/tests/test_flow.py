"""Full platform flow with a fake Director, fake Stripe and the mock GPU worker."""

import hashlib
import hmac
import io
import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import billing, gpu, tasks
from app.config import settings
from app.dispatch import apply_job_result_in_new_session
from app.main import app
from vf_contracts import LexiconEntry, ModulePlan, SegmentPlan, Storyboard, Template

WORDS = "Prime the pump fully before each shift so air never reaches the line"


def seg(order, template, asset=None, title=""):
    return SegmentPlan(order=order, template=template, narration=f"{WORDS} and check the HbA1c value.",
                       on_screen_title=title, on_screen_bullets=["Open valve", "Run ten seconds"],
                       asset_id=asset, motion_prompt="slow orbit" if template == Template.AI_SHOWCASE else "",
                       negative_prompt="", focus_region=None, jargon=["HbA1c"], source_refs=["D1-c1"])


class FakePlanner:
    llm = SimpleNamespace(usage={"input": 1000, "output": 200})

    async def plan(self, corpus, brief, org_lexicon=None):
        assert corpus.chunks and corpus.images, "corpus should contain uploaded doc + image"
        assert brief.presenter_available
        sb = Storyboard(project_title="Pump", language="en", audience=brief.audience,
                        total_target_seconds=brief.target_minutes * 60, modules=[
                            ModulePlan(order=1, title="Meet the pump", summary="", learning_objectives=[],
                                       target_seconds=60, segments=[
                                           seg(1, Template.AI_SHOWCASE, "IMG1", "Meet the pump"),
                                           seg(2, Template.SLIDE_PRESENTER_PIP, title="Priming")]),
                            ModulePlan(order=2, title="Daily checks", summary="", learning_objectives=[],
                                       target_seconds=60, segments=[
                                           seg(1, Template.KEN_BURNS, "IMG1", "Checks"),
                                           seg(2, Template.SLIDE_PRESENTER_PIP, title="Recap")])],
                        lexicon=[LexiconEntry(term="HbA1c", respelling="H-B-A-one-C",
                                              ipa="eɪtʃ biː eɪ wʌn siː", language="en", note="lab")])
        return {"en": sb}


class FakeStripe:
    def __init__(self):
        self.sessions = []
        self.v1 = SimpleNamespace(
            customers=SimpleNamespace(create=lambda params: SimpleNamespace(id="cus_123")),
            checkout=SimpleNamespace(sessions=SimpleNamespace(create=self._create)))

    def _create(self, params, options=None):
        s = SimpleNamespace(id=f"cs_test_{len(self.sessions)}", url="https://checkout.stripe.test/x", params=params)
        self.sessions.append(s)
        return s


def stripe_sig(payload: bytes, secret: str) -> str:
    t = int(time.time())
    v1 = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={t},v1={v1}"


def send_stripe(client, event: dict):
    body = json.dumps(event).encode()
    return client.post("/webhooks/stripe", content=body,
                       headers={"Stripe-Signature": stripe_sig(body, settings.stripe_webhook_secret),
                                "Content-Type": "application/json"})


def png_bytes(color, size=(800, 600)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(tasks, "_planner", lambda: FakePlanner())
    fake_stripe = FakeStripe()
    billing.set_stripe(fake_stripe)
    gpu.set_provider(gpu.LocalProvider(on_result=apply_job_result_in_new_session, inline=True))
    with TestClient(app) as c:
        c.fake_stripe = fake_stripe
        yield c


def new_org(client, name="Acme Medical", region="us"):
    r = client.post("/admin/orgs", json={"name": name, "data_region": region},
                    headers={"X-Admin-Token": "admin_token"})
    assert r.status_code == 200, r.text
    return r.json()["id"], {"Authorization": f"Bearer {r.json()['api_key']}"}


def test_full_flow(client):
    org_id, H = new_org(client)

    # Public price calculator
    q = client.post("/quote", json={"target_minutes": 120, "languages": 1}).json()
    assert q["total_cents"] == 149_000 and "est_cogs_cents" not in q

    pid = client.post("/projects", json={"name": "Pump X200 Onboarding"}, headers=H).json()["id"]
    r = client.put(f"/projects/{pid}/brief", headers=H, json={
        "audience": "ICU nurses", "tone": "authoritative & clinical", "languages": ["en"],
        "target_minutes": 5, "creative_direction": "Calm, precise, no hype."})
    assert r.json()["quote"]["total_cents"] > 0

    up = lambda kind, name, data, mime: client.post(  # noqa: E731
        f"/projects/{pid}/assets", headers=H, data={"kind": kind},
        files={"file": (name, data, mime)}).json()
    assert up("product_image", "pump.png", png_bytes((20, 80, 160)), "image/png")["label"] == "IMG1"
    assert up("document", "manual.txt", b"The X200 must be primed.\n\nCheck HbA1c.", "text/plain")["label"] == "D1"
    assert up("presenter_photo", "me.png", png_bytes((190, 150, 130), (600, 600)), "image/png")["label"] == "PRESENTER1"
    bad = client.post(f"/projects/{pid}/assets", headers=H, data={"kind": "logo"},
                      files={"file": ("x.exe", b"MZ", "application/x-msdownload")})
    assert bad.status_code == 415

    # Director
    assert client.post(f"/projects/{pid}/direct", headers=H).json()["status"] == "directing"
    p = client.get(f"/projects/{pid}", headers=H).json()
    assert p["status"] == "storyboard_ready", p["error"]
    sb = client.get(f"/projects/{pid}/storyboard", headers=H).json()
    assert len(sb["modules"]) == 2 and sb["modules"][0]["segments"][0]["template"] == "ai_showcase"

    # Approval gate: can't pay before preview + lexicon sign-off
    blockers = client.get(f"/projects/{pid}/checkout", headers=H).json()["blockers"]
    assert any("preview" in b for b in blockers) and any("pronunciation" in b for b in blockers)
    assert client.post(f"/projects/{pid}/checkout", headers=H).status_code == 409

    lex = client.get(f"/projects/{pid}/lexicon", headers=H).json()
    assert [x["term"] for x in lex] == ["HbA1c"] and not lex[0]["approved"]
    audio = client.post(f"/projects/{pid}/lexicon/{lex[0]['id']}/preview", headers=H).json()["audio_url"]
    assert Path(audio.removeprefix("file://")).exists()

    # 30-second preview (inline mock GPU)
    r = client.post(f"/projects/{pid}/preview", headers=H)
    assert r.status_code == 200, r.text
    assert client.get(f"/projects/{pid}", headers=H).json()["status"] == "preview_ready"
    clips = client.get(f"/projects/{pid}/preview", headers=H).json()["clips"]
    assert {c["template"] for c in clips} == {"ai_showcase", "slide_presenter_pip"}

    assert client.post(f"/projects/{pid}/lexicon/approve-all", headers=H).json()["approved"] == 1
    assert client.get(f"/projects/{pid}/checkout", headers=H).json()["blockers"] == []

    # Approve & pay
    url = client.post(f"/projects/{pid}/checkout", headers=H).json()["checkout_url"]
    assert url.startswith("https://checkout.stripe.test")
    session = client.fake_stripe.sessions[-1]
    amount = session.params["line_items"][0]["price_data"]["unit_amount"]
    # Storyboard is locked while the checkout is open
    seg_id = sb["modules"][0]["segments"][1]["id"]
    assert client.patch(f"/projects/{pid}/segments/{seg_id}", headers=H,
                        json={"narration": "x"}).status_code == 409

    # Forged webhook is rejected
    bad = client.post("/webhooks/stripe", content=b"{}", headers={"Stripe-Signature": "t=1,v1=00"})
    assert bad.status_code == 400

    paid_event = {"id": "evt_1", "object": "event", "type": "checkout.session.completed", "data": {"object": {
        "id": session.id, "object": "checkout.session", "mode": "payment", "payment_status": "paid",
        "amount_total": amount, "payment_intent": "pi_1"}}}
    assert send_stripe(client, paid_event).status_code == 200
    p = client.get(f"/projects/{pid}", headers=H).json()
    assert p["status"] == "delivered", p["error"]
    prog = client.get(f"/projects/{pid}/progress", headers=H).json()["batch"]
    # The 2 preview segments were reused from cache; only 2 new segments hit the GPU.
    assert prog["cached"] == 2 and prog["to_render"] == 2 and prog["percent"] == 100.0

    # Webhook redelivery is idempotent
    assert send_stripe(client, paid_event).status_code == 200

    d = client.get(f"/projects/{pid}/delivery", headers=H).json()
    zpath = Path(d["zips"]["en"].removeprefix("file://"))
    with zipfile.ZipFile(zpath) as z:
        names = set(z.namelist())
        manifest = json.loads(z.read("manifest.json"))
    assert {"en/01-meet-the-pump.mp4", "en/02-daily-checks.srt", "manifest.json"} <= names
    assert len(manifest["modules"]) == 2 and manifest["total_duration_s"] > 20

    # Re-render requires the portal plan
    assert client.post(f"/projects/{pid}/rerender", headers=H).status_code == 402
    send_stripe(client, {"id": "evt_2", "object": "event", "type": "customer.subscription.updated",
                         "data": {"object": {"id": "sub_1", "object": "subscription", "customer": "cus_123",
                                             "status": "active"}}})
    # Edit one sentence -> only that segment re-renders
    r = client.patch(f"/projects/{pid}/segments/{seg_id}", headers=H,
                     json={"narration": "New firmware primes the pump in half the time."})
    assert r.status_code == 200
    assert client.post(f"/projects/{pid}/rerender", headers=H).json()["status"] == "queued"
    p = client.get(f"/projects/{pid}", headers=H).json()
    assert p["status"] == "delivered", p["error"]
    prog = client.get(f"/projects/{pid}/progress", headers=H).json()["batch"]
    assert prog["kind"] == "rerender" and prog["to_render"] == 1 and prog["cached"] == 3


def test_tenant_isolation_and_callbacks(client):
    _, H1 = new_org(client, "Tenant A")
    _, H2 = new_org(client, "Tenant B", region="eu")
    pid = client.post("/projects", json={"name": "Secret launch"}, headers=H1).json()["id"]
    assert client.get(f"/projects/{pid}", headers=H2).status_code == 404
    assert client.get(f"/projects/{pid}/storyboard", headers=H2).status_code == 404
    assert client.get("/projects", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/admin/orgs", json={"name": "x"}, headers={"X-Admin-Token": "wrong"}).status_code == 403

    from app.models import Organization
    from app.storage import get_storage
    org_b = Organization(id="b" * 32, name="B", api_key_hash="h")
    with pytest.raises(PermissionError):
        get_storage().presign_get(org_b, f"tenants/{'a' * 32}/assets/x.png")

    body = json.dumps({"event": "done", "batch_id": "nope", "results": []}).encode()
    assert client.post("/internal/render-callback", content=body,
                       headers={"X-VF-Signature": "bad"}).status_code == 401
    good = hmac.new(b"cb_secret", body, hashlib.sha256).hexdigest()
    assert client.post("/internal/render-callback", content=body,
                       headers={"X-VF-Signature": good}).status_code == 200


def test_illegal_transitions_rejected():
    from app.models import Project, ProjectStatus
    p = Project(org_id="x", name="p", status=ProjectStatus.DRAFT)
    with pytest.raises(ValueError):
        p.transition(ProjectStatus.QUEUED)   # can't skip straight to paid rendering
