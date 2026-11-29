# Agent Substrate and AX on GKE

Companion Kubernetes and Agent Executor (AX) manifests for the blog post *Getting Started with Agent Substrate and Agent Executor (AX) on GKE* (ppiconsulting.dev, November 2026).

Tested live against:

- GKE `1.37.2-gke.1606000` (Rapid channel, DNS-only control plane)
- [Agent Substrate](https://github.com/agent-substrate/substrate) `v1.0.0` (`ghcr.io` pre-built images, gVisor `runsc` v7)
- [substrate-gke](https://github.com/ai-on-gke/substrate-gke) bootstrap and teardown tooling
- [AX (Agent Executor)](https://github.com/google/ax) `v0.4.0-rc.2` (`ax.io/v1alpha1`)

## Files

- `workerpool.yaml`: two-replica gVisor `WorkerPool` (`ate.dev/v1`) pinned to the published Agent Substrate `v1.0.0` worker digest (adapted from `google/ax/examples/workerpool.yaml`, Apache 2.0).
- `ax_demo_manifest.yaml`: multi-resource `ax.io/v1alpha1` manifest creating `docs-egress-gw` (`Gateway` allowing `example.com`), `tutorial-ws` (pre-warmed `Workspace`), `warm-task` (bound to workspace and gateway), and `isolated-task` (default-deny, no gateway).

## Quickstart

Prerequisite: bootstrap GKE 1.37+ with `ai-on-gke/substrate-gke`, deploy the Agent Substrate `v1.0.0` control plane via `ate-setup`, and install `ax` (`v0.4.0-rc.2`). Replace `example-gcp-project` with your own GCP project ID when running the article commands.

```bash
# 1. Create the warm gVisor worker pool
kubectl apply -f workerpool.yaml
kubectl get workerpools -A
kubectl ate get workers

# 2. Install AX on the active kube context
ax install

# 3. Apply the Gateway, pre-warmed Workspace, and both Tasks
ax apply -f ax_demo_manifest.yaml
ax describe workspace tutorial-ws
ax get tasks

# 4. Resume and test egress boundaries
ax resume task warm-task
ax ssh warm-task -- sh -c "
  curl -sS -o /dev/null -w 'HTTP %{http_code}\n' --max-time 10 https://example.com
  curl -sS -o /dev/null -w 'HTTP %{http_code}\n' --max-time 10 https://httpbin.org/get || echo BLOCKED
"

ax resume task isolated-task
ax ssh isolated-task -- sh -c \
  "curl -sS -o /dev/null -w 'HTTP %{http_code}\n' --max-time 8 https://example.com 2>&1; echo exit=\$?"
```

When finished, stop the local tunnel and run `teardown.sh` from your parent directory containing `substrate-gke/` (with your bootstrap env vars exported) so no billable nodes remain:

```bash
ax tunnel stop
NO_DEV_ENV=1 ./substrate-gke/tools/setup-gcp/teardown.sh --all
```

*Disclaimer: Views and opinions are my own and do not represent Google.*
