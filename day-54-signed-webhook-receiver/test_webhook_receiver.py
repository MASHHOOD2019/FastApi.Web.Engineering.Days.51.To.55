"""Tests for the signed webhook receiver core. Stdlib unittest only."""

import json
import unittest

from webhook_receiver import Decision, Secret, WebhookReceiver, sign

NOW = 1_767_225_600
CURRENT = b"current-secret-0123456789abcdef"
PREVIOUS = b"previous-secret-0123456789abcde"
UNKNOWN = b"attacker-secret-0123456789abcd"


def make_body(event_id="evt_1", **overrides):
    payload = {
        "event_id": event_id,
        "event_type": "evaluation.completed",
        "job_id": "job_4815",
        "status": "completed",
        "score": 87.5,
    }
    payload.update(overrides)
    return json.dumps(payload).encode("utf-8")


class ReceiverTest(unittest.TestCase):
    def setUp(self):
        self.now = float(NOW)
        self.receiver = WebhookReceiver(
            secrets=[Secret(CURRENT), Secret(PREVIOUS, expires_at=NOW + 3600)],
            clock=lambda: self.now,
        )

    def deliver(self, body, timestamp=NOW, secret=CURRENT, signature=None):
        sig = signature if signature is not None else sign(secret, timestamp, body)
        return self.receiver.receive(body, str(timestamp), sig)

    def test_valid_delivery_accepted(self):
        result = self.deliver(make_body())
        self.assertIs(result.decision, Decision.ACCEPTED)
        self.assertEqual(result.event["job_id"], "job_4815")

    def test_duplicate_event_id_acknowledged_not_reprocessed(self):
        self.assertIs(self.deliver(make_body()).decision, Decision.ACCEPTED)
        result = self.deliver(make_body())
        self.assertIs(result.decision, Decision.DUPLICATE)
        self.assertIsNone(result.event)

    def test_tampered_body_rejected(self):
        body = make_body()
        sig = sign(CURRENT, NOW, body)
        result = self.deliver(body.replace(b"87.5", b"99.9"), signature=sig)
        self.assertIs(result.decision, Decision.BAD_SIGNATURE)

    def test_unknown_secret_rejected(self):
        result = self.deliver(make_body(), secret=UNKNOWN)
        self.assertIs(result.decision, Decision.BAD_SIGNATURE)

    def test_missing_signature_rejected(self):
        result = self.receiver.receive(make_body(), str(NOW), None)
        self.assertIs(result.decision, Decision.BAD_SIGNATURE)

    def test_stale_timestamp_rejected_even_with_valid_signature(self):
        result = self.deliver(make_body(), timestamp=NOW - 301)
        self.assertIs(result.decision, Decision.STALE_TIMESTAMP)

    def test_future_timestamp_beyond_window_rejected(self):
        result = self.deliver(make_body(), timestamp=NOW + 301)
        self.assertIs(result.decision, Decision.STALE_TIMESTAMP)

    def test_timestamp_at_window_edge_accepted(self):
        result = self.deliver(make_body(), timestamp=NOW - 300)
        self.assertIs(result.decision, Decision.ACCEPTED)

    def test_previous_secret_accepted_during_rotation(self):
        result = self.deliver(make_body(), secret=PREVIOUS)
        self.assertIs(result.decision, Decision.ACCEPTED)

    def test_previous_secret_rejected_after_expiry(self):
        self.now = float(NOW + 3601)
        body = make_body()
        result = self.receiver.receive(
            body, str(NOW + 3601), sign(PREVIOUS, NOW + 3601, body)
        )
        self.assertIs(result.decision, Decision.BAD_SIGNATURE)

    def test_oversized_payload_rejected_before_parsing(self):
        body = b"x" * (64 * 1024 + 1)
        result = self.deliver(body)
        self.assertIs(result.decision, Decision.OVERSIZED)

    def test_payload_exactly_at_cap_not_oversized(self):
        receiver = WebhookReceiver(
            secrets=[Secret(CURRENT)], max_payload_bytes=256,
            clock=lambda: float(NOW),
        )
        body = make_body(data={"pad": ""})
        pad = 256 - len(body)
        body = make_body(data={"pad": "p" * pad})
        self.assertEqual(len(body), 256)
        result = receiver.receive(body, str(NOW), sign(CURRENT, NOW, body))
        self.assertIs(result.decision, Decision.ACCEPTED)

    def test_invalid_json_with_valid_signature_is_malformed(self):
        result = self.deliver(b"this is not json")
        self.assertIs(result.decision, Decision.MALFORMED)

    def test_missing_required_field_is_malformed(self):
        payload = json.loads(make_body())
        del payload["job_id"]
        result = self.deliver(json.dumps(payload).encode("utf-8"))
        self.assertIs(result.decision, Decision.MALFORMED)
        self.assertIn("job_id", result.reason)

    def test_unknown_event_type_is_malformed(self):
        result = self.deliver(make_body(event_type="job.exploded"))
        self.assertIs(result.decision, Decision.MALFORMED)

    def test_score_out_of_range_is_malformed(self):
        result = self.deliver(make_body(score=140))
        self.assertIs(result.decision, Decision.MALFORMED)

    def test_boolean_score_is_malformed(self):
        result = self.deliver(make_body(score=True))
        self.assertIs(result.decision, Decision.MALFORMED)

    def test_invalid_timestamp_header_is_malformed(self):
        body = make_body()
        result = self.receiver.receive(body, "not-a-time", sign(CURRENT, NOW, body))
        self.assertIs(result.decision, Decision.MALFORMED)

    def test_dedup_expires_after_ttl(self):
        receiver = WebhookReceiver(
            secrets=[Secret(CURRENT)], tolerance_seconds=300,
            dedup_ttl_seconds=300, clock=lambda: self.now,
        )
        body = make_body()
        first = receiver.receive(body, str(NOW), sign(CURRENT, NOW, body))
        self.assertIs(first.decision, Decision.ACCEPTED)
        self.now = float(NOW + 301)
        later = NOW + 301
        second = receiver.receive(body, str(later), sign(CURRENT, later, body))
        self.assertIs(second.decision, Decision.ACCEPTED)

    def test_dedup_store_is_bounded(self):
        receiver = WebhookReceiver(
            secrets=[Secret(CURRENT)], dedup_max_entries=3,
            clock=lambda: float(NOW),
        )
        for i in range(5):
            body = make_body(event_id=f"evt_{i}")
            result = receiver.receive(body, str(NOW), sign(CURRENT, NOW, body))
            self.assertIs(result.decision, Decision.ACCEPTED)
        self.assertEqual(len(receiver._dedup), 3)

    def test_short_secret_rejected_at_construction(self):
        with self.assertRaises(ValueError):
            Secret(b"too-short")

    def test_dedup_ttl_shorter_than_window_rejected(self):
        with self.assertRaises(ValueError):
            WebhookReceiver(
                secrets=[Secret(CURRENT)], tolerance_seconds=300,
                dedup_ttl_seconds=60,
            )

    def test_no_secrets_rejected(self):
        with self.assertRaises(ValueError):
            WebhookReceiver(secrets=[])


if __name__ == "__main__":
    unittest.main(verbosity=2)
