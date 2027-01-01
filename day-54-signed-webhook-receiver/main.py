"""Demo: one realistic delivery sequence against the receiver core."""

import json

from webhook_receiver import Secret, WebhookReceiver, sign

NOW = 1_767_225_600  # fixed clock so the demo output is reproducible
CURRENT = b"current-secret-0123456789abcdef"
PREVIOUS = b"previous-secret-0123456789abcde"


def deliver(receiver, label, body, timestamp, secret):
    result = receiver.receive(body, str(timestamp), sign(secret, timestamp, body))
    print(f"{label:<34} -> {result.decision.value:<16} {result.reason}")


def main() -> None:
    receiver = WebhookReceiver(
        secrets=[
            Secret(CURRENT),
            Secret(PREVIOUS, expires_at=NOW + 3600),  # rotation overlap
        ],
        clock=lambda: float(NOW),
    )
    body = json.dumps(
        {
            "event_id": "evt_9f27c1",
            "event_type": "evaluation.completed",
            "job_id": "job_4815",
            "status": "completed",
            "score": 87.5,
            "data": {"model": "eval-runner-v3", "cases": 240},
        }
    ).encode("utf-8")

    print("Signed webhook receiver demo (AI evaluation job events)")
    deliver(receiver, "valid delivery", body, NOW, CURRENT)
    deliver(receiver, "sender retry, same event_id", body, NOW, CURRENT)
    deliver(receiver, "signed with previous secret", body.replace(b"9f27c1", b"9f27c2"),
            NOW, PREVIOUS)
    tampered = body.replace(b"87.5", b"99.9")
    result = receiver.receive(tampered, str(NOW), sign(CURRENT, NOW, body))
    print(f"{'tampered score, old signature':<34} -> "
          f"{result.decision.value:<16} {result.reason}")
    deliver(receiver, "replayed capture, 1 hour old", body, NOW - 3600, CURRENT)
    oversized = b"x" * (64 * 1024 + 1)
    result = receiver.receive(oversized, str(NOW), sign(CURRENT, NOW, oversized))
    print(f"{'oversized payload':<34} -> {result.decision.value:<16} {result.reason}")


if __name__ == "__main__":
    main()
