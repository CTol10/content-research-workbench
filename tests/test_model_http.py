import requests

from analysis_agent import model_http


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.payload = payload
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


def test_post_json_retries_with_backoff_and_records_usage(monkeypatch):
    before = model_http.METRICS.snapshot()
    sleeps = []
    outcomes = [
        requests.ConnectionError("network down"),
        FakeResponse(503, {"detail": "busy"}),
        FakeResponse(
            200,
            {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        ),
    ]

    def fake_post(_url, **_kwargs):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(model_http.requests, "post", fake_post)
    monkeypatch.setattr(model_http.time, "sleep", sleeps.append)
    result = model_http.post_json(
        "https://example.com/chat/completions",
        headers={},
        payload={},
        timeout=5,
        model="test-model",
        endpoint="test",
    )
    after = model_http.METRICS.snapshot()
    assert result["choices"][0]["message"]["content"] == "ok"
    assert sleeps == [0.5, 1.0]
    assert after["calls"] - before["calls"] == 3
    assert after["failures"] - before["failures"] == 2
    assert after["successes"] - before["successes"] == 1
    assert after["retries"] - before["retries"] == 2
    overlap = {key: after[key] - before[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
    assert overlap == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    assert after["latency_ms"]["max"] >= before["latency_ms"]["max"]


def test_post_json_gives_up_after_max_attempts(monkeypatch):
    import pytest

    sleeps = []
    attempts = []

    def fake_post(_url, **_kwargs):
        attempts.append(1)
        raise requests.Timeout("slow")

    monkeypatch.setattr(model_http.requests, "post", fake_post)
    monkeypatch.setattr(model_http.time, "sleep", sleeps.append)
    with pytest.raises(requests.Timeout):
        model_http.post_json(
            "https://example.com/chat/completions",
            headers={},
            payload={},
            timeout=5,
            endpoint="test",
            max_attempts=2,
        )
    assert len(attempts) == 2 and len(sleeps) == 1
