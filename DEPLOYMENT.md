# Report-only deployment

The deployed Oracle ARM64 dashboard serves the measured decision benchmark, the deterministic policy reference, and the archived orchestration comparison. It serves 96 offline and 36 archived live orchestration trials, alongside the ten-case decision benchmark. [Dashboard](http://141.148.198.115:8503/) · [Health](http://141.148.198.115:8503/healthz) · [Decision report](http://141.148.198.115:8503/api/decision-benchmark)

Milestone 8 was verified externally on 2026-12-23. The native Linux ARM64 image passed five Edge Playwright checks after cutover, including the report API, scenario filtering, trajectory inspection and mobile layout. The direct raw-output and API documentation paths returned HTTP 404. The other applications on the VM stayed healthy with identical container IDs and start times.

## Build the image

The Docker context includes the report API, frontend build inputs, pinned runtime dependencies and three sanitized artifacts. The image contains no credential files, provider client, benchmark runner or raw replies. On ARM64, build natively. Building or running ARM64 on another architecture requires appropriate emulation.

```sh
docker buildx build --platform linux/arm64 --load -t sentineleval-report:local .
docker run --rm --read-only \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --cpus=0.5 --memory=256m --memory-swap=256m --pids-limit=64 \
  -p 127.0.0.1:8503:8100 sentineleval-report:local
```

Open the local dashboard at `http://127.0.0.1:8503/`. The image runs as UID/GID 10001, checks `/healthz` every 15 seconds and uses a read-only filesystem. Runtime health tests and the browser report exercise the static dashboard and sanitized API only.

## Public release and rollback

The active image is `sentineleval:report-e92edac4` at digest `sha256:f79d9a1c1212b9e75c31ff301bd2f0340195fa99d24ccb706b8bf73d8d6b02e5`. The previous release image, `sentineleval:report-70dcee1a`, remains available for rollback.

To release an updated image, verify a candidate on loopback first. Reuse the existing public interface, port 8503, resource limits and allowed public host configured via `SENTINELEVAL_PUBLIC_HOST`. Keep the prior container stopped with its original configuration and retain its image. Recheck the public API and dashboard after switching the binding. To roll back, stop only the current SentinelEval container, restore the previous SentinelEval container, and verify the public health endpoint.
