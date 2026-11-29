# AI-Driven SDLC on Google Cloud: Harbor on GKE

Companion paired evaluation tasks and Cloud Build CI configuration for the blog post *The Modern AI-Driven SDLC on Google Cloud: Hands-On Sandboxed Evals with Harbor on GKE* (ppiconsulting.dev, November 2026).

Tested live against [Harbor](https://github.com/harbor-framework/harbor) `v0.27.0` (`harbor[gke]`), `terminus-2`, and `vertex_ai/gemini-3.8-flash` on `global` over host-side Application Default Credentials (no static API keys).

## Files

- `dataset/ledger-baseline/`: synthetic Python standard-library webhook JSONL ledger task (`schema_version = "1.4"`) with starter `ledger.py`, `cli.py`, `test_basic.py`, oracle `solution/solve.sh`, and deterministic JUnit XML verifier (`tests/test.sh` + `tests/test_state.py`).
- `dataset/ledger-with-skill/`: identical task plus `environment/app/AGENTS.md` and `environment/app/SKILL.md` defining the repository release contract.
- `cloudbuild.yaml`: minimal Cloud Build CI gate using per-build ephemeral namespaces (`harbor-eval-${BUILD_ID}`), `timeout: "1800s"`, and `options.logging: CLOUD_LOGGING_ONLY` for custom user-managed service accounts.

The verifier has 10 checks: 4 core functional checks plus 6 release-contract checks tied to rules listed only in `SKILL.md`. Even an ideal `ledger-baseline` run is therefore capped at `0.400` (`4/10`), while the 4 core checks give the apples-to-apples functional comparison.

## Quickstart

```bash
uv venv .harbor-venv --python 3.12
uv pip install --python .harbor-venv/bin/python "harbor[gke]==0.27.0" google-auth certifi
source .harbor-venv/bin/activate

export PROJECT_ID=example-gcp-project
export REGION=europe-west2
export AR_REPO=harbor-eval-repo

gcloud auth application-default login --project="${PROJECT_ID}"
export GOOGLE_CLOUD_PROJECT="${PROJECT_ID}"
export GOOGLE_CLOUD_LOCATION=global
# LiteLLM upstream provider env vars targeting Gemini Enterprise Agent Platform via ADC
export VERTEXAI_PROJECT="${PROJECT_ID}"
export VERTEXAI_LOCATION=global
```

Grant your GKE node service account `roles/artifactregistry.reader` on `${AR_REPO}`, create the `harbor-eval` namespace, and validate sanity bounds before running model trials:

```bash
GKE_FLAGS=(
  --env gke
  --ek cluster_name=substrate-blog-demo
  --ek "region=${REGION}"
  --ek namespace=harbor-eval
  --ek "registry_location=${REGION}"
  --ek "registry_name=${AR_REPO}"
  --ek "project_id=${PROJECT_ID}"
)

# Smoke bounds (nop = 0.0, oracle = 1.0)
harbor run -p ./dataset/ledger-baseline -a oracle "${GKE_FLAGS[@]}" \
  --jobs-dir ./harbor_gke_jobs --job-name gke-oracle-baseline
harbor run -p ./dataset/ledger-with-skill -a nop "${GKE_FLAGS[@]}" \
  --jobs-dir ./harbor_gke_jobs --job-name gke-nop-with-skill
harbor run -p ./dataset/ledger-with-skill -a oracle "${GKE_FLAGS[@]}" \
  --jobs-dir ./harbor_gke_jobs --job-name gke-oracle-with-skill

# Paired N=3 experiment
harbor run -p ./dataset/ledger-baseline -a terminus-2 -m vertex_ai/gemini-3.8-flash \
  -k 3 --n-concurrent 3 "${GKE_FLAGS[@]}" --jobs-dir ./harbor_gke_jobs --job-name gke-exp-baseline
harbor run -p ./dataset/ledger-with-skill -a terminus-2 -m vertex_ai/gemini-3.8-flash \
  -k 3 --n-concurrent 3 "${GKE_FLAGS[@]}" --jobs-dir ./harbor_gke_jobs --job-name gke-exp-with-skill

# Browse trajectories locally after trials complete
harbor view ./harbor_gke_jobs --host 127.0.0.1 --port 18081 --jobs
```

For `cloudbuild.yaml`, replace the placeholder `harbor-ci:v1` image with a pinned release tag or `@sha256` digest bundling Python 3.12, `gcloud`, `kubectl`, and `gke-gcloud-auth-plugin`. Remember to delete the `harbor-eval` namespace, Artifact Registry repo, and ephemeral cluster once done.

*Disclaimer: Views and opinions are my own and do not represent Google.*
