# Agent Substrate and AX on GKE

Companion Kubernetes and Agent Executor (AX) manifests for the blog post *Getting Started with Agent Substrate and Agent Executor (AX) on GKE* (ppiconsulting.dev, November 2026).

Tested live on November 29, 2026 against:

- GKE `1.37.2-gke.1606000` (Rapid channel, DNS-only control plane, `europe-west2-a`)
- [Agent Substrate](https://github.com/agent-substrate/substrate) `v1.0.0` (`ghcr.io` pre-built images, gVisor `runsc` v7)
- [substrate-gke](https://github.com/ai-on-gke/substrate-gke) bootstrap and teardown tooling
- [AX (Agent Executor)](https://github.com/google/ax) `v0.4.0-rc.2` (`ax.io/v1alpha1`)
- Shallow clone of [pallets/flask](https://github.com/pallets/flask) tag `3.1.3` (commit `22d9247`)

## Files

- `workerpool.yaml`: two-replica gVisor `WorkerPool` (`ate.dev/v1`, `500m`/`1Gi` requests, `2`/`2Gi` limits, leaving `1984Mi` schedulable per pod) pinned to the published Agent Substrate `v1.0.0` worker digest.
- `ax_demo_manifest.yaml`: five-document `ax.io/v1alpha1` manifest creating:
  - `setup-egress-gw`: setup-only `Gateway` allowing `github.com`, `*.github.com`, `*.githubusercontent.com`, `pypi.org`, and `files.pythonhosted.org`.
  - `runtime-api-gw`: runtime `Gateway` allowing `postman-echo.com` and swapping `x-api-key` from `ate-secret://k8s.io/default/default/demo-api-creds/api-key` outside gVisor.
  - `flask-dev-ws`: immutable `Workspace` (1 CPU, `1Gi` memory, digest-pinned `ax-runner`) bound to `setup-egress-gw`, shallow-cloning `pallets/flask` (`3.1.3`), writing an inline `AGENTS.md`, and running wheel-only `pip install --no-cache-dir --no-compile --disable-pip-version-check --only-binary=:all: -q --target /workspace/.deps ...`.
  - `pr-agent`: warm-snapshot `Task` (omits `spec.profile`) bound to `flask-dev-ws` and `runtime-api-gw` with `DEMO_API_KEY=placeholder`, `PYTHONPATH=/workspace/flask/src:/workspace/.deps`, and `sessionId: "pr-review-001"`.
  - `isolated-audit`: air-gapped fan-out `Task` booted from the exact same `flask-dev-ws` snapshot tag with no `Gateway`.

## Quickstart

Prerequisite: bootstrap GKE 1.37+ with `ai-on-gke/substrate-gke`, deploy the Agent Substrate `v1.0.0` control plane via `ate-setup`, and install `ax` (`v0.4.0-rc.2`). Export `PROJECT_ID`, `PROJECT_NUMBER` (required by `teardown.sh`), `BUCKET_NAME` (56 characters or fewer), `CLUSTER_NAME`, and `CLUSTER_LOCATION` using your own Google Cloud project.

```bash
# 1. Create the warm gVisor worker pool
kubectl apply -f workerpool.yaml
kubectl get workerpools -A
kubectl ate get workers

# 2. Install AX on the active kube context
ax install

# 3. Create the synthetic Secret WITHOUT ax.io/credential=true first
kubectl create secret generic demo-api-creds -n default \
  --from-literal=api-key=ax-demo-injected-key-outside-gvisor \
  --dry-run=client -o yaml | kubectl apply -f -

# 4. Apply the Gateways, pre-warmed Flask Workspace, and both Tasks
ax apply -f ax_demo_manifest.yaml
ax describe workspace flask-dev-ws
ax get tasks

# 5. Resume pr-agent and verify setup-only hosts are blocked at DNS
ax resume task pr-agent
ax ssh pr-agent -- sh -c '
  env | grep -iE "DEMO_API_KEY|PYTHONPATH|AX_" | sort
  curl -sS -o /dev/null -w "HTTP %{http_code}\n" --max-time 10 https://pypi.org/simple/ 2>&1; echo exit=$?
  curl -sS -o /dev/null -w "HTTP %{http_code}\n" --max-time 10 https://github.com 2>&1; echo exit=$?
'

# 6. Probe secret-header injection via Python urllib (returns HTTP 403 before labeling)
ax ssh pr-agent -- python3 -c '
import os, ssl, urllib.error, urllib.request
ctx = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE"))
hdrs = {"User-Agent": "substrate-demo/1.0", "Accept": "application/json",
        "x-api-key": os.environ["DEMO_API_KEY"]}
req = urllib.request.Request("https://postman-echo.com/headers", headers=hdrs)
try:
    with urllib.request.urlopen(req, context=ctx, timeout=15) as r:
        srv = r.headers.get("server")
        print(f"HTTP {r.status} server={srv!r}")
        print(r.read().decode().strip())
except urllib.error.HTTPError as e:
    srv = e.headers.get("server")
    print(f"HTTP {e.code} server={srv!r} body={e.read().decode()!r}")
'

# 7. Label the Secret (no ConfigMap edit or restart needed) and re-run step 6 -> HTTP 200 injected
#    Re-run with "x-api-key" removed from hdrs to confirm Envoy adds no header when omitted
kubectl label secret demo-api-creds -n default --overwrite ax.io/credential=true

# 8. Fan out an air-gapped copy from the exact same pre-warmed snapshot tag
ax resume task isolated-audit
ax ssh isolated-audit -- sh -c '
  git -c safe.directory=/workspace/flask -C /workspace/flask describe --tags --always
  curl -sS -o /dev/null -w "HTTP %{http_code}\n" --max-time 8 https://postman-echo.com/headers 2>&1; echo exit=$?
'
```

## Notes from the live run

- **Why Python `urllib` instead of `curl` for `postman-echo.com`:** Under our 1 vCPU gVisor sandbox, `curl 8.14.1` (`OpenSSL/3.5.9`) exceeded Envoy `mitm_listener`'s `listener_filters_timeout: 1s` before sending TLS ClientHello (`exit 35`, `filter_chain_not_found`, `sni: null`, `flags: "NR"`). Pre-loading `SSL_CERT_FILE` before opening the TCP socket via `ssl.create_default_context()` succeeded immediately. Pass a custom `User-Agent` header so Cloudflare does not block Python's default `Python-urllib` header.
- **`pytest` version pin:** `ax_demo_manifest.yaml` matches our live run verbatim with `pytest` unpinned, which installed `pytest 9.2.0` and caused 31 setup errors in Flask `3.1.3`'s `tests/conftest.py` line 19 (removed `_pytest.monkeypatch.notset`). Pin `pytest==8.4.1` in `spec.setup.commands` if you want to run Flask `3.1.3`'s bundled test suite unmodified.
- **Why wheel-only `--target` instead of `venv`:** `python3 -m venv` (`ensurepip`) and `pip install -e` pegged 1 vCPU at 296.5s of CPU time and hit `ax apply`'s 300-second deadline before reaching PyPI.
- **Restored snapshot ownership:** Restored workspace files appear owned by `1000:1000`, while `ax ssh` runs as `uid=0`. Pass `-c safe.directory=/workspace/flask` to read Git metadata, and run agent processes as `uid 1000` when modifying repository directories.
- **Filtering `ext-proc` logs:** Run `kubectl -n ate-system logs deployment/atenet-egress -c ext-proc | grep -v "Checking health"` to skip the per-second health-check lines when inspecting policy denials.
- **`ax-system` pod placement:** Default `ax install` places `ax-postgres-0` and `ax-server` on `substrate-node-pool` rather than the tainted `ate-system-infra` or `ate-postgres` pools. Add tolerations and node selectors for production isolation.

## Live benchmark summary (November 29, 2026)

| Metric | Live reading |
| :--- | ---: |
| `setup-gcp bootstrap` (9 steps) | 346.7s |
| `ate-setup deploy ate-system` (`v1.0.0`) | 84.7s |
| `workerpool.yaml` ready (2 replicas) | 6.3s |
| `ax install` (`v0.4.0-rc.2`) | 59.1s |
| `ax apply` pre-warm (`flask-dev-ws`, wheel-only) | 269.0s |
| `pr-agent` first warm resume | 3.23s (~83x faster) |
| `isolated-audit` warm fan-out resume | 3.65s (~74x faster) |
| `ax suspend` 4-cycle mean (half-up) | 1.416s (range 0.297s to 2.632s) |
| `ax resume` 4-cycle mean (half-up) | 3.262s (range 3.197s to 3.379s) |
| Uncompressed `/workspace` end size | 14.96 MiB (`15,687,750 B`) |
| Cloud Storage base tag (`tags/4c6d698b-...`) | 1.48 KiB (9 objects) |
| Cloud Storage Flask tag (`tags/74b882ff-...`) | 7.21 MiB (9 objects, ~3.9x zstd on `fs/`) |
| Cloud Storage `pr-agent` checkpoint (`actors/6587d476-...`) | 9.26 MiB (9 objects, self-contained disk diff) |
| Cloud Storage bucket total | 16.47 MiB (27 objects, `17,268,198 B`) |
| Full `teardown.sh --all` (verified zero remaining resources) | 652.9s (~10.9 min) |

Using the `9.26 MiB` (`9,706,170 B`) checkpoint size, 1,000 suspended Flask-scale agents require roughly `9.0 GiB` (`9.7 GB` decimal) of Cloud Storage.

## Teardown

When finished, stop the local tunnel and run `teardown.sh` from your parent directory containing `substrate-gke/` (with your bootstrap env vars exported) so no billable nodes remain:

```bash
ax tunnel stop
NO_DEV_ENV=1 ./substrate-gke/tools/setup-gcp/teardown.sh --all
```

## Attribution

- `workerpool.yaml` is adapted from `google/ax/examples/workerpool.yaml` (Apache 2.0). Agent Substrate and `substrate-gke` are also licensed under Apache 2.0.
- The workspace manifest clones [pallets/flask](https://github.com/pallets/flask) (BSD-3-Clause) and installs [pytest](https://github.com/pytest-dev/pytest) (MIT) plus Flask's runtime wheel dependencies during setup.

*Disclaimer: Views and opinions are my own and do not represent Google.*
