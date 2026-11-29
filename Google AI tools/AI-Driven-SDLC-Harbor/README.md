# AI-Driven SDLC on Google Cloud: Harbor on GKE

Companion paired evaluation tasks, reusable OWASP hardening `SKILL.md`, and Cloud Build CI configuration for the blog post *AI-Driven SDLC on Google Cloud: Testing Agents with Harbor* (ppiconsulting.dev, December 2026).

Tested live on November 29, 2026 against [Harbor](https://github.com/harbor-framework/harbor) `v0.27.0` (`harbor[gke]`, Apache 2.0), `terminus-2`, and `vertex_ai/gemini-3.8-flash` on `global` over host-side Application Default Credentials (no static API keys).

## Files

- `dataset/fastapi-expenses-baseline/`: runnable multi-file FastAPI + SQLite Expense Tracker microservice (`schema_version = "1.4"`, `480s` agent timeout) with `app/{__init__,config,models,auth,db,main}.py`, existing happy-path `tests/test_smoke.py`, `service.Dockerfile` (copied to `/app/Dockerfile` inside the task container), `requirements.txt`, `pytest.ini`, `receipts/sample_receipt.txt`, hardened reference `solution/solve.sh`, and deterministic JUnit XML verifier (`tests/test.sh` + `tests/test_state.py`).
- `dataset/fastapi-expenses-with-skill/`: identical microservice, prompt (`instruction.md`), and verifier, plus `environment/AGENTS.md` and a reusable 9-point OWASP FastAPI and Docker security hardening `environment/SKILL.md` (no leaked test assertions or hidden schema names).
- `cloudbuild.yaml`: minimal Cloud Build CI gate using per-build ephemeral namespaces (`harbor-eval-${BUILD_ID}`), `timeout: "1800s"`, `options.logging: CLOUD_LOGGING_ONLY` for custom user-managed service accounts, and a dual merge check (at least 4 of 5 scored trials and mean reward at least `0.80`).

All 10 deterministic checks in `tests/test_state.py` evaluate standard public OWASP and container-hardening practices (combining route-level tests with static source and Dockerfile checks in `test_04`, `test_05`, and `test_10`), so both paired arms can legitimately score `1.000` (`10/10`). The route-level security tests also verify happy-path and legitimate owner flows so endpoints cannot be disabled to pass.

## Live k=5 results (November 29, 2026, GKE 1.36.4, europe-west2-a)

| Arm / smoke job | Agent | Trials | Exceptions | Mean score | Harbor runtime | Total model cost |
| :--- | :--- | ---: | ---: | :--- | ---: | ---: |
| `gke-oracle-baseline` | `oracle` | 1 | 0 | `1.000` (10/10) | 1m 35s | $0.00 |
| `gke-nop-with-skill` | `nop` | 1 | 0 | `0.000` (0/10) | 1m 33s | $0.00 |
| `gke-oracle-with-skill` | `oracle` | 1 | 0 | `1.000` (10/10) | 18s (cached) | $0.00 |
| `gke-exp-baseline` | `terminus-2` | 5 | 3 (`AgentTimeoutError`) | `0.380` (19/50)* | 8m 45s | $2.00 ($0.40/trial) |
| `gke-exp-with-skill` | `terminus-2` | 5 | 0 | `1.000` (50/50) | 8m 11s | $1.77 ($0.35/trial) |

\*Even if you credit baseline for all 7 strict verifier-policy cells (keeping a legacy `hashlib.md5` verification fallback in `test_04` on 4 trials, and falling back to `"id"` with HTTP 200 instead of HTTP 400/422 in `test_02` on 3 trials), baseline reaches `0.520` (`26/50`) versus `1.000` (`50/50`) with `SKILL.md`. Total live model spend across all 10 trials was `$3.77`.

## Local quickstart (no GCP required)

Run the starter microservice directly on your laptop (for local exploration only, since the starter code contains intentional vulnerabilities):

```bash
cd dataset/fastapi-expenses-baseline/environment
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest -q tests/test_smoke.py
uvicorn app.main:app --reload
```

Or validate the Harbor `nop` (`0.0`) and `oracle` (`1.0`) sanity bounds locally with plain Docker:

```bash
TASK=./dataset/fastapi-expenses-baseline
docker build -t local-fastapi-baseline:v1 "${TASK}/environment"
docker run --rm local-fastapi-baseline:v1 pytest -q /app/tests/test_smoke.py

# Lower bound (nop = 0.0)
docker run --rm -v "$(pwd)/${TASK}/tests:/tests:ro" \
  local-fastapi-baseline:v1 bash /tests/test.sh

# Upper bound (oracle = 1.0)
docker run --rm -v "$(pwd)/${TASK}/solution:/solution:ro" \
  -v "$(pwd)/${TASK}/tests:/tests:ro" \
  local-fastapi-baseline:v1 bash -c "bash /solution/solve.sh && bash /tests/test.sh"
```

## GKE quickstart

```bash
uv venv .harbor-venv --python 3.12
uv pip install --python .harbor-venv/bin/python "harbor[gke]==0.27.0" google-auth certifi
source .harbor-venv/bin/activate

export PROJECT_ID=example-gcp-project
export REGION=europe-west2
export ZONE=europe-west2-a
export CLUSTER_NAME=harbor-eval-demo
export AR_REPO=harbor-eval-repo

gcloud auth application-default login --project="${PROJECT_ID}"
export GOOGLE_CLOUD_PROJECT="${PROJECT_ID}"
export GOOGLE_CLOUD_LOCATION=global
# LiteLLM upstream provider env vars targeting Gemini Enterprise Agent Platform via ADC
export VERTEXAI_PROJECT="${PROJECT_ID}"
export VERTEXAI_LOCATION=global
```

Provision a three-node `e2-standard-4` GKE cluster (enough headroom for 5 concurrent 1 vCPU / 2 GiB trial pods), create `${AR_REPO}` in Artifact Registry, grant your node service account `roles/artifactregistry.reader`, and create the `harbor-eval` namespace:

```bash
gcloud container clusters create "${CLUSTER_NAME}" \
  --zone "${ZONE}" --project "${PROJECT_ID}" \
  --machine-type e2-standard-4 --num-nodes 3 \
  --release-channel regular \
  --scopes https://www.googleapis.com/auth/cloud-platform --quiet

export CLOUDSDK_CONTAINER_USE_APPLICATION_DEFAULT_CREDENTIALS=false
gcloud container clusters get-credentials "${CLUSTER_NAME}" \
  --zone "${ZONE}" --project "${PROJECT_ID}"

gcloud artifacts repositories create "${AR_REPO}" \
  --repository-format=docker --location="${REGION}" --project="${PROJECT_ID}"

PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
gcloud artifacts repositories add-iam-policy-binding "${AR_REPO}" \
  --location="${REGION}" --project="${PROJECT_ID}" \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/artifactregistry.reader" --quiet

kubectl create namespace harbor-eval
```

Run the smoke checks and paired `k=5` experiment:

```bash
export CLOUDSDK_STORAGE_PARALLEL_COMPOSITE_UPLOAD_ENABLED=False

GKE_FLAGS=(
  --env gke
  --ek "cluster_name=${CLUSTER_NAME}"
  --ek "region=${REGION}"
  --ek namespace=harbor-eval
  --ek "registry_location=${REGION}"
  --ek "registry_name=${AR_REPO}"
  --ek "project_id=${PROJECT_ID}"
)

# Smoke bounds (nop = 0.0, oracle = 1.0)
harbor run -p ./dataset/fastapi-expenses-baseline -a oracle "${GKE_FLAGS[@]}" \
  --jobs-dir ./harbor_gke_jobs --job-name gke-oracle-baseline
harbor run -p ./dataset/fastapi-expenses-with-skill -a nop "${GKE_FLAGS[@]}" \
  --jobs-dir ./harbor_gke_jobs --job-name gke-nop-with-skill
harbor run -p ./dataset/fastapi-expenses-with-skill -a oracle "${GKE_FLAGS[@]}" \
  --jobs-dir ./harbor_gke_jobs --job-name gke-oracle-with-skill

# Paired k=5 experiment
harbor run -p ./dataset/fastapi-expenses-baseline -a terminus-2 -m vertex_ai/gemini-3.8-flash \
  -k 5 --n-concurrent 5 "${GKE_FLAGS[@]}" --jobs-dir ./harbor_gke_jobs --job-name gke-exp-baseline
harbor run -p ./dataset/fastapi-expenses-with-skill -a terminus-2 -m vertex_ai/gemini-3.8-flash \
  -k 5 --n-concurrent 5 "${GKE_FLAGS[@]}" --jobs-dir ./harbor_gke_jobs --job-name gke-exp-with-skill

# Browse trajectories locally after trials complete
harbor view ./harbor_gke_jobs --host 127.0.0.1 --port 18081 --jobs
```

For `cloudbuild.yaml`, replace the placeholder `harbor-ci:v1` image with a pinned release tag or `@sha256` digest bundling Python 3.12, `gcloud`, `kubectl`, and `gke-gcloud-auth-plugin`. Remember to delete the `harbor-eval` namespace, Artifact Registry repo, and ephemeral cluster once done, and confirm empty output from `gcloud container clusters list` and `gcloud artifacts repositories list`.

## Acknowledgements

Uses open-source [Harbor](https://github.com/harbor-framework/harbor) (Apache 2.0), FastAPI (MIT), Pydantic (MIT), Uvicorn (BSD-3-Clause), HTTPX (BSD-3-Clause), and pytest (MIT).

*Disclaimer: Views and opinions in this post are my own and do not represent Google.*
