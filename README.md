# VideoFactory: multi-tenant "Prompt-to-Hours" video platform

Businesses upload raw material (manuals, spec sheets, URLs, product photos, UI screenshots, brand rules)
plus a direction brief. An LLM **Director** turns that into a modular curriculum with scripts, visual
templates, image-to-video prompts and a pronunciation lexicon. The client reviews and edits it, hears the
pronunciations, watches a 30-second sample, and pays. Burst GPUs then render hours of subtitled 1080p
video, with no manual editing and no idle GPU time.

```
apps/web               Next.js client app: landing + live pricing, upload/brief, storyboard review, progress, delivery
packages/contracts     Shared pydantic contracts: Storyboard, RenderJob, segment hashing, pricing/COGS
services/director      LLM Director (Claude): docs + brief -> structured Storyboard (+ concierge CLI)
services/gpu-worker    Burst GPU worker: TTS, captions, image-to-video, presenter, FFmpeg compose/assembly
services/api           FastAPI + Postgres + Celery: tenancy, approval gate, Stripe, GPU dispatch, delivery
```

## How a project flows

```
 upload + brief ──► Director (Claude) ──► STORYBOARD_READY ──► client edits script / approves lexicon
                                                │                       (Kokoro TTS previews on CPU)
                                                ▼
                                   capped 30 s preview render (GPU) ──► PREVIEW_READY
                                                │
                       "Approve & Pay" ─► Stripe Checkout ─► webhook (signed, amount + version checked)
                                                │
                     dispatch: hash every segment ─► skip cached ─► shard ─► RunPod/Modal (scale-to-zero)
                                                │                        │ HMAC-signed progress callbacks
                                                ▼                        ▼
                       CPU assembly: concat (stream copy) ─► -16 LUFS two-pass ─► chapters ─► SRT ─► zip
                                                │
                                           DELIVERED ──► edit a sentence ─► 1-click re-render (1 segment)
```

The project state machine (`services/api/app/models.py::TRANSITIONS`) rejects every other transition,
so for example there's no path from "draft" to "rendering" that skips payment.

## The five "generate first" pieces

| # | Piece | Where |
|---|---|---|
| 1 | Monorepo structure | this tree |
| 2 | DB schema: `Organization`, `Project`, `DirectionBrief`, `Asset`, `Module`, `Segment`, `PronunciationRule`, `RenderBatch`, `Invoice` | `services/api/app/models.py` |
| 3 | LLM Director | `services/director/director/planner.py` |
| 4 | GPU pipeline with segment hash caching + FFmpeg assembly | `services/gpu-worker/worker/pipeline.py` |
| 5 | Stripe payment gate + GPU auto-scale trigger, callbacks and stall reaper | `services/api/app/billing.py`, `dispatch.py`, `gpu.py`, `tasks.py` |

### Director (`planner.py`)
- **Outline** call over the whole corpus produces modules, objectives and per-module time budgets that sum to the purchased runtime.
- **Module** calls run concurrently. Each returns segments with a template, a spoken-word script (~150 wpm), slide text, the asset to animate, image-to-video motion and negative prompts, a focus region, jargon, and the source chunk IDs it drew from.
- **Lexicon** call returns a respelling and IPA for every jargon term. Terms the client already approved on past projects are reused and not asked again.
- **Translate** runs per extra language. The visual plan is shared across languages, so diffusion clips are rendered once.
- **Repair** is a deterministic pass with no LLM: unknown asset IDs, presenter templates without a presenter, ungrounded segments, duration drift. These surface as review warnings for the client.
- Uses Claude structured outputs (schema-valid JSON, then validated again with pydantic), adaptive thinking, and streaming. The corpus prefix is prompt-cached, so the per-module calls don't pay for the manual again. Server-side refusal **fallbacks** are on (`fallbacks="default"`). If you'd rather a declined request simply fail, delete those two lines in `ClaudeStructured.call`.
- Oversized corpora are refused with a clear message instead of being silently truncated.

### Caching (why re-renders cost cents)
Hashes are computed by the API (`vf_contracts/render.py`) at three layers:

| Layer | Hash inputs | On hit |
|---|---|---|
| final segment | audio hash + visual hash + overlays + brand | segment isn't sent to a GPU at all |
| narration | normalized text + voice + **only lexicon rules that occur in this text** | worker downloads instead of TTS |
| raw clip | template + asset sha + prompt + seed (+ audio for lip-synced presenters) | worker downloads instead of diffusion |

Diffusion clips are rendered at a fixed length and retimed to the narration (slowdown, then forward/reverse
looping), so script edits and translations reuse them. Caches are **per tenant**, never shared, because a
cross-tenant cache hit would reveal that another customer rendered the same content. Previews render with
the Director's proposed pronunciations, so approving them unchanged turns the paid render's preview segments
into cache hits. The tests assert both of these behaviors.

### Guardrails
- **Approval gate before GPU spend**: checkout is blocked until the preview is rendered and seen, every lexicon rule is approved, and the script fits the purchased runtime (+10%). Previews are capped at 3 per project, 2 segments each. The storyboard is locked while checkout is open, and the webhook re-checks the amount and storyboard version.
- **Zero idle burn**: RunPod Serverless (min workers 0, short idle timeout) or Modal (`scaledown_window`). Big batches are sharded (`SEGMENTS_PER_GPU_JOB`) so turnaround depends on parallelism. A Celery beat reaper cancels stalled jobs.
- **Tenant isolation**: every query is scoped by org (another tenant's project returns 404). Storage keys are forced under `tenants/{org_id}/`. **GPU workers never get storage credentials**: they receive presigned URLs for exactly the objects in their job. Scratch directories are purged per segment and per job.
- **EU toggle**: `Organization.data_region = eu` routes storage to the EU-jurisdiction bucket and rendering to the EU RunPod endpoint. It never silently falls back to US.

### Pricing (`vf_contracts/pricing.py`)
Priced on runtime, with COGS tracked per invoice. With the default assumptions:

| Package | Price | Est. COGS | Margin |
|---|---|---|---|
| 30 min | $399 | ~$6 | ~98.6% |
| 120 min | $1,490 | ~$22 | ~98.5% |
| 120 min × 3 languages + voice + avatar | $4,028 | ~$47 | ~98.8% |

COGS comes from `GPU_SECONDS_PER_OUTPUT_SECOND` per template. Replace those numbers with measured
`RenderBatch.gpu_seconds` once real models run.

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e packages/contracts -e services/director -e services/gpu-worker -e "services/api[dev]"

# Tests (CPU only: real FFmpeg, stand-in models, fake Stripe + fake LLM)
(cd services/director && pytest -q) && (cd services/gpu-worker && pytest -q) && (cd services/api && pytest -q)

# Whole stack on a laptop (mock GPU engines)
cp .env.example .env    # then: docker compose up --build
curl -X POST localhost:8000/admin/orgs -H "X-Admin-Token: $ADMIN_TOKEN" -H 'content-type: application/json' \
     -d '{"name":"Acme"}'          # returns the org API key; paste it at http://localhost:3000/connect
```

### Concierge MVP (first 3–5 clients, before self-serve)
```bash
export ANTHROPIC_API_KEY=...
vf-director --brief brief.json --out client/ manual.pdf photo1.jpg --url https://client.com/product
#  -> client/storyboard.en.json + storyboard.en.md (send the .md for sign-off)
python -m worker.build_all client/storyboard.en.json --assets client/assets \
       --presenter client/presenter.jpg --out client/out --cache client/cache   # on one GPU box
#  -> client/out/<project>-en.zip   (re-run after edits: only changed segments render)
```
Set `NEXT_PUBLIC_CONCIERGE_PAYMENT_LINK` / `NEXT_PUBLIC_INTAKE_FORM_URL` and the landing page shows the
Stripe Payment Link and intake form buttons.

### Hosting
- **Web:** GitHub Pages (static export), deployed by `.github/workflows/pages.yml`.
- **API + worker + Postgres + Redis:** Render Blueprint (`render.yaml`). For step-by-step setup (R2, secrets, first org,
  connecting the site, Stripe webhook, switching to RunPod), see [`deploy/RENDER.md`](deploy/RENDER.md).

## Not done yet: decisions and work left for you
- **Presenter lip-sync**: LivePortrait animates a photo from a *driving video*; it does not lip-sync to audio. The worker chains LivePortrait with an audio-driven lip-sync model (MuseTalk or LatentSync) through `VF_LIPSYNC_CMD`. Pick the model, check its license for commercial use, and add the wrapper plus a licensed driving clip under `services/gpu-worker/third_party/`.
- **Real model runs are untested here**: Kokoro, F5-TTS, faster-whisper, LTX-Video/Wan 2.2 and LivePortrait calls follow their documented APIs but have only run in mock mode. Do one real GPU run before the first client. Kokoro doesn't support German; use F5-TTS there. Kokoro's phoneme alphabet is IPA-like but not exact, which the audio preview is there to catch.
- **Auth**: the MVP uses org API keys (stored in localStorage in the web app). Add real user auth and SSO before self-serve.
- **Migrations**: tables are created with `create_all` on startup. Add Alembic before the first production deploy.
- **Email** on delivery (TODO in `tasks.assemble_project`), the embeddable/searchable portal, and screen-recording ingestion (the asset kind exists but the Director doesn't read recordings yet).
- **GDPR**: the EU toggle covers storage and GPUs. The Director's LLM calls also process client documents, so cover that in your DPA and sub-processor list.
