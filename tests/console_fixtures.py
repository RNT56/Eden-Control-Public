"""Synthetic local trials for console and browser integration tests."""

import shutil


def make_trial(root, name, at):
    from deploy import servers
    from tests.test_runtime import BASE, HEAD, RuntimeIntegrationTests
    from verifier.evidence import digest

    target = root / ".local/trials" / name
    target.mkdir(mode=0o700, parents=True)
    demo = RuntimeIntegrationTests()
    demo.setUp()
    try:
        demo.at = at
        data = (root / "pilot/example.patch").read_bytes()
        summary = {
            "schema": "eden.pilot-summary/v1",
            "mode": "fixture-only",
            "supervised_promotion_credit": False,
            "base": BASE,
            "candidate": HEAD,
            "patch": {"digest": digest(data), "paths": ["message.txt"]},
        }
        for issue, label in enumerate(["positive", "negative"], start=1):
            row, _ = demo.verifying(issue)
            packet, verdict, directory = demo.packet(row, decision="accept" if issue == 1 else "reject")
            demo.coordinator.record(row["id"], row["version"], packet)
            shutil.copytree(directory / row["attempt"], target / row["attempt"])
            summary[label] = {k: verdict[k] for k in ("task", "attempt", "cleanup", "decision", "checks")}
            summary[label].update(proof=packet["proof"], expiry=verdict["expires"])
        demo.coordinator.close()
        (target / "state").mkdir(mode=0o700)
        shutil.copyfile(demo.root / "eden.sqlite3", target / "state/eden.sqlite3")
        servers._write(target / "summary.json", summary)
    finally:
        demo.doCleanups()
    return summary
