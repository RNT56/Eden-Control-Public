# Model alarms and monitoring budgets

The island is the unit of evidence. A log reading identifies a server. Every rack and system service on its island repeats the **host** signal above its own health lamps. The coordinator, workstation, vault, repositories and other islands keep their own state. A warning never identifies a particular container as compromised.

## Interaction

- The shield goes to the most urgent live island. Hovering a model identifies its host warning. Select a workload and choose **Host threats** to inspect the reason, source coverage and recent activity.
- Use **Test lights** in the shield inspector for an island with monitoring off. Choose Watch, High or Critical to check the model in either projection. Label the test locally, keep the real shield and measurements unchanged and cancel on exit, lost visibility, host change, a real reading or 20 seconds without a selection.
- Keep the 3D camera, selection lifts, flat zoom, rotation and collapse transition intact. The effects ignore pointer input. Pause and reduced motion preserve the shape and color of the warning without a moving light.

| Reading | Model treatment | Meaning |
| --- | --- | --- |
| Off, missing, unreadable, stale or below thresholds | No alarm hardware | Check the shield for coverage |
| Watch | One steady amber lamp | Review recent activity |
| High | Two orange lamps and a breathing perimeter strip | Inspect the largest threshold crossing |
| Critical | Three crimson lamps and an illuminated perimeter | Verify the flagged SSH session |

The active model count never controls brightness. Keep the highest intensity local to the chassis. Avoid full-screen flashes, sound, new light sources and additional shadow passes.

## Runtime contract

1. Only a fresh live reading can drive a real alarm. A failed request, expiry after 25 seconds, or losing visibility clears the real cues. Poll at 2.5 seconds while monitoring, back off when idle, and bound slow requests. A late read cannot overwrite a newer operator decision.
2. Keep the [existing 60-second thresholds and three-hour limit](threats.md). Maintain one-minute totals as five-second observations change. Overview requests read only twelve recent buckets per active host. Only the inspected host can include history in a response. A hidden tab retains no chart or sample.
3. Budget a maximum of two extra batched draw calls per alarming island, independent of workload count. Reuse geometry across alert levels. Avoid uploads of unchanged transforms, keep health separate and avoid a second animation loop.
4. Verify expiry, clearing, source loss, repeated windows, isolation, interrupted requests, mobile layouts and motion settings using artificial data. The local benchmark measures projection, redaction and JSON encoding on 16 hosts with three full hours each. It excludes the network, server collection and graphics time.

No new listener, disk history, external service, log permission, deployment action or automated response is part of this design.

## Local measurements

Run `python3 -m console.threat_benchmark` and `node console/racks-check.mjs` to measure the synthetic workloads on your own machine.
