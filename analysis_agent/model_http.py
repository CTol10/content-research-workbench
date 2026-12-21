"""Shared JSON HTTP client for LLM calls: retries, backoff and usage metrics."""

import logging
import os
import threading
import time

import requests

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
DEFAULT_MAX_ATTEMPTS = 3


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


class ModelMetrics:
    """Thread-safe aggregate counters for model HTTP calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._calls = 0
        self._successes = 0
        self._failures = 0
        self._retries = 0
        self._prompt_tokens = 0
        self._completion_tokens = 0
        self._total_tokens = 0
        self._latency_total_ms = 0.0
        self._latency_max_ms = 0.0
        self._cost_usd = 0.0
        self._by_model: dict[str, dict[str, float]] = {}

    def record_attempt(self, model: str, latency_ms: float, *, success: bool, usage: dict | None = None) -> None:
        prompt, completion, total = _token_counts(usage)
        input_rate = _env_float("RESEARCH_MODEL_INPUT_COST_PER_1M", 0.0)
        output_rate = _env_float("RESEARCH_MODEL_OUTPUT_COST_PER_1M", 0.0)
        cost = prompt / 1_000_000 * input_rate + completion / 1_000_000 * output_rate
        with self._lock:
            self._calls += 1
            if success:
                self._successes += 1
            else:
                self._failures += 1
            self._prompt_tokens += prompt
            self._completion_tokens += completion
            self._total_tokens += total
            self._latency_total_ms += latency_ms
            self._latency_max_ms = max(self._latency_max_ms, latency_ms)
            self._cost_usd += cost
            bucket = self._by_model.setdefault(
                model or "unknown",
                {
                    "calls": 0,
                    "failures": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "latency_ms": 0.0,
                    "estimated_cost_usd": 0.0,
                },
            )
            bucket["calls"] += 1
            bucket["failures"] += 0 if success else 1
            bucket["prompt_tokens"] += prompt
            bucket["completion_tokens"] += completion
            bucket["latency_ms"] += latency_ms
            bucket["estimated_cost_usd"] += cost

    def record_retry(self) -> None:
        with self._lock:
            self._retries += 1

    def snapshot(self) -> dict:
        with self._lock:
            calls = self._calls
            return {
                "calls": calls,
                "successes": self._successes,
                "failures": self._failures,
                "retries": self._retries,
                "prompt_tokens": self._prompt_tokens,
                "completion_tokens": self._completion_tokens,
                "total_tokens": self._total_tokens,
                "latency_ms": {
                    "total": round(self._latency_total_ms, 2),
                    "average": round(self._latency_total_ms / calls, 2) if calls else 0.0,
                    "max": round(self._latency_max_ms, 2),
                },
                "estimated_cost_usd": round(self._cost_usd, 6),
                "pricing_configured": bool(
                    _env_float("RESEARCH_MODEL_INPUT_COST_PER_1M", 0.0)
                    or _env_float("RESEARCH_MODEL_OUTPUT_COST_PER_1M", 0.0)
                ),
                "by_model": {
                    name: {key: round(value, 6) if isinstance(value, float) else value for key, value in values.items()}
                    for name, values in self._by_model.items()
                },
            }


def _token_counts(usage: dict | None) -> tuple[int, int, int]:
    if not isinstance(usage, dict):
        return 0, 0, 0
    prompt = usage.get("prompt_tokens", usage.get("input_tokens", 0))
    completion = usage.get("completion_tokens", usage.get("output_tokens", 0))
    total = usage.get("total_tokens", 0)
    prompt = prompt if isinstance(prompt, int) else 0
    completion = completion if isinstance(completion, int) else 0
    total = total if isinstance(total, int) else prompt + completion
    return prompt, completion, total


METRICS = ModelMetrics()


def _retry_delay(attempt: int, response=None) -> float:
    header = getattr(response, "headers", None) or {}
    retry_after = header.get("Retry-After") if isinstance(header, dict) else None
    if retry_after:
        try:
            return min(max(float(retry_after), 0.0), 30.0)
        except ValueError:
            logger.debug("忽略无效的 Retry-After 响应头: %r", retry_after)
    base = _env_float("RESEARCH_LLM_BACKOFF_SECONDS", 0.5)
    return min(base * (2 ** (attempt - 1)), 4.0)


def post_json(
    url: str,
    *,
    headers: dict,
    payload: dict,
    timeout: float,
    model: str = "",
    endpoint: str = "",
    max_attempts: int | None = None,
) -> dict:
    """POST JSON with bounded retries/backoff and usage/latency accounting."""
    attempts = max_attempts or int(_env_float("RESEARCH_LLM_MAX_ATTEMPTS", DEFAULT_MAX_ATTEMPTS))
    attempts = max(1, attempts)
    for attempt in range(1, attempts + 1):
        started = time.perf_counter()
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=timeout)
        except requests.RequestException as error:
            elapsed = (time.perf_counter() - started) * 1000
            METRICS.record_attempt(model, elapsed, success=False)
            if attempt >= attempts:
                logger.warning(
                    "模型请求失败 endpoint=%s model=%s attempt=%d: %s", endpoint or url, model, attempt, error
                )
                raise
            delay = _retry_delay(attempt)
            METRICS.record_retry()
            logger.warning(
                "模型请求异常，%.2fs 后重试 endpoint=%s attempt=%d: %s", delay, endpoint or url, attempt, error
            )
            time.sleep(delay)
            continue

        elapsed = (time.perf_counter() - started) * 1000
        status = getattr(response, "status_code", 200)
        if status in RETRYABLE_STATUS and attempt < attempts:
            METRICS.record_attempt(model, elapsed, success=False)
            delay = _retry_delay(attempt, response)
            METRICS.record_retry()
            logger.warning(
                "模型服务返回 %s，%.2fs 后重试 endpoint=%s attempt=%d", status, delay, endpoint or url, attempt
            )
            time.sleep(delay)
            continue
        try:
            response.raise_for_status()
        except requests.RequestException as error:
            METRICS.record_attempt(model, elapsed, success=False)
            logger.warning("模型请求失败 endpoint=%s model=%s status=%s: %s", endpoint or url, model, status, error)
            raise
        try:
            data = response.json()
        except ValueError:
            METRICS.record_attempt(model, elapsed, success=False)
            raise
        usage = data.get("usage") if isinstance(data, dict) else None
        METRICS.record_attempt(model, elapsed, success=True, usage=usage)
        logger.info(
            "模型调用 model=%s endpoint=%s latency_ms=%.1f usage=%s",
            model or "unknown",
            endpoint or url,
            elapsed,
            usage,
        )
        return data
    raise RuntimeError("unreachable")
