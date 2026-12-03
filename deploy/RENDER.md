# Hosting the API on Render

`render.yaml` at the repo root is a Render Blueprint. It creates:

| Resource | Render type | Plan | ~Cost |
|---|---|---|---|
| `videofactory-api` | Web service (Docker, `services/api/Dockerfile`) | Starter | $7/mo |
| `videofactory-worker` | Background worker (Celery worker + beat, same image) | Starter | $7/mo |
| `videofactory-db` | Postgres 16 | Basic 256 MB | ~$6/mo |
| `videofactory-redis` | Key Value (Redis-compatible) | Free | $0 |

The GPU work isn't included. It runs on RunPod and is billed per second only while a render is running.

## 1. Create the R2 buckets (5 min)

1. In Cloudflare, go to **R2 → Create bucket** and create `videofactory-us`. For EU tenants, also create `videofactory-eu` with jurisdiction **EU**.
2. Create an API token under **R2 → Manage API tokens → Create API token**. Give it *Object Read & Write* on those buckets. Note the **Access Key ID**, the **Secret Access Key** and the **S3 endpoint** (`https://<account-id>.r2.cloudflarestorage.com`; the EU endpoint is `https://<account-id>.eu.r2.cloudflarestorage.com`).

## 2. Deploy the Blueprint

1. Go to Render: **New → Blueprint**. Connect GitHub if Render asks you to, and give it access to `eagleyecorp/aivideofilm`.
2. Pick the repo and the branch that holds `render.yaml`. Render reads the file and lists the four resources.
3. Fill in the secret prompts. You'll be asked for each value once per service.
   - `S3_ENDPOINT_URL`, `S3_ENDPOINT_URL_EU` (leave EU blank if you don't have an EU bucket), `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`: the R2 values from step 1.
   - `ANTHROPIC_API_KEY` (worker): this is what the Director uses.
   - `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` (API): blank is fine for now; checkout returns 503 until you set them.
   - `RUNPOD_*` (worker): blank is fine for now.
4. Click **Apply**. The first build takes about 5 minutes.

## 3. Check it

```bash
API=https://videofactory-api.onrender.com     # use the URL Render shows for the API
curl $API/healthz                              # {"ok":true}
```

If Render assigned a different hostname, because the name was taken, change `PUBLIC_API_URL` in the
**videofactory-shared** environment group to match.

## 4. Create the first organization

Copy `ADMIN_TOKEN` from **Environment groups → videofactory-shared**. Render generated it for you.

```bash
curl -X POST $API/admin/orgs -H "x-admin-token: $ADMIN_TOKEN" \
     -H 'content-type: application/json' -d '{"name":"Acme Medical","data_region":"us"}'
# -> {"id": "...", "api_key": "vf_live_..."}   (the key is shown once; store it)
```

## 5. Point the website at the API

In GitHub, go to **Settings → Secrets and variables → Actions → Variables** and add `API_URL` set to the API URL.
Then run **Actions → pages → Run workflow**. The site now shows **Projects** and **API key**. Paste the
`vf_live_...` key on the API key page.

CORS already allows `https://eagleyecorp.github.io` because it's derived from `WEB_URL`. Add any other
front-end origins as a comma-separated `CORS_ORIGINS` variable.

## 6. Stripe (when you're ready to charge)

1. In the Stripe dashboard, go to **Developers → Webhooks → Add endpoint**: `$API/webhooks/stripe`.
2. Subscribe it to these events:
   - `checkout.session.completed`
   - `checkout.session.async_payment_succeeded`
   - `checkout.session.expired`
   - `charge.refunded`
   - `customer.subscription.*`
3. Put the signing secret in `STRIPE_WEBHOOK_SECRET` and your secret key in `STRIPE_SECRET_KEY`. Both go on the API service.

## 7. Real rendering (RunPod)

The worker starts with `GPU_PROVIDER=local` and `VF_ENGINE_MODE=mock`. It renders real 1080p MP4s with FFmpeg, but the narration is a placeholder tone and there is no AI motion. You can test the whole flow from brief to delivery zip this way. To switch to production rendering:

1. Build `services/gpu-worker/Dockerfile.gpu`, push it, and create a RunPod **Serverless** endpoint from it.
   Set Min workers = 0 so it scales to zero, and set the env var `VF_CALLBACK_SECRET` to the same value as in the shared group.
2. Set `RUNPOD_API_KEY` and `RUNPOD_ENDPOINT_ID_US` (and `_EU`) on the worker.
3. In the shared group, set `GPU_PROVIDER=runpod` and delete `VF_ENGINE_MODE`.

## Notes

- Tables are created on startup (`init_db`). Add Alembic before the first schema change that needs to preserve production data.
- An EU data region is handled per tenant through the EU bucket. If you need the API itself hosted in the EU, change `region: oregon` to `frankfurt` for all resources before the first deploy. Render can't move existing resources between regions.
