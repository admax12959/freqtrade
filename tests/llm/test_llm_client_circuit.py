from datetime import UTC, datetime
from typing import Any

import httpx
import orjson
from hypothesis import given
from hypothesis import strategies as st

from freqtrade.llm.circuit_breaker import CircuitBreaker, UsageBudgetGuard
from freqtrade.llm.client import OpenAICompatClient, ProviderRuntimeConfig
from freqtrade.llm.ssrf import SSRFPolicy
from freqtrade.llm.types import CircuitState, CriticDecisionPayload, ErrorClass, LLMRole


def _provider(**overrides: Any) -> ProviderRuntimeConfig:
    base: dict[str, Any] = {
        "id": "p1",
        "name": "Local 8001",
        "base_url": "http://127.0.0.1:8001/v1",
        "model": "himalaya-qwen4-35b-a3b-uncensored",
        "api_key": "",
        "response_format_mode": "json_schema",
        "send_chat_template_kwargs": True,
        "timeout_connect_s": 1.0,
        "timeout_read_s": 2.0,
        "max_tokens": 256,
    }
    base.update(overrides)
    return ProviderRuntimeConfig(**base)


async def test_client_handles_valid_response_and_payload_options() -> None:
    captured_body: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_body.update(orjson.loads(request.content))
        assert "Authorization" not in request.headers
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": (
                                '{"action":"long","confidence":0.81,'
                                '"risk_scale":0.7,"reason":"趋势确认"}'
                            )
                        },
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30},
            },
        )

    client = OpenAICompatClient(
        ssrf_policy=SSRFPolicy(),
        transport=httpx.MockTransport(handler),
    )
    try:
        out = await client.complete_decision(
            _provider(response_format_mode="json_object", send_chat_template_kwargs=False),
            system_prompt="sys",
            user_prompt="usr",
            min_confidence=0.55,
        )
        assert out.error_class == ErrorClass.NONE
        assert out.payload is not None and out.payload.action == "long"
        assert captured_body["response_format"] == {"type": "json_object"}
        assert "chat_template_kwargs" not in captured_body
        assert out.prompt_tokens == 120 and out.completion_tokens == 30
    finally:
        await client.aclose()


async def test_client_fault_injection_matrix():
    scenarios = [
        (
            lambda _req: (_ for _ in ()).throw(httpx.ReadTimeout("read timed out")),
            ErrorClass.TIMEOUT,
        ),
        (
            lambda _req: (_ for _ in ()).throw(httpx.ConnectError("connection reset")),
            ErrorClass.CONNECTION_ERROR,
        ),
        (
            lambda _req: httpx.Response(
                502, headers={"content-type": "text/html"}, text="<html>502 Bad Gateway</html>"
            ),
            ErrorClass.HTTP_5XX,
        ),
        (
            lambda _req: httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text="<html>Cloudflare Tunnel Down</html>",
            ),
            ErrorClass.HTTP_5XX,
        ),
        (
            lambda _req: httpx.Response(
                302, headers={"location": "http://169.254.169.254/latest/meta-data/"}
            ),
            ErrorClass.SSRF_BLOCKED,
        ),
        (
            lambda _req: httpx.Response(429, text="rate limited"),
            ErrorClass.RATE_LIMITED,
        ),
        (
            lambda _req: httpx.Response(400, text="bad request"),
            ErrorClass.HTTP_4XX,
        ),
    ]

    for handler, expected_err in scenarios:
        client = OpenAICompatClient(
            ssrf_policy=SSRFPolicy(),
            transport=httpx.MockTransport(handler),
        )
        try:
            out = await client.complete_decision(
                _provider(), system_prompt="sys", user_prompt="usr"
            )
            assert out.error_class == expected_err
            assert out.payload is None
        finally:
            await client.aclose()


def test_circuit_breaker_and_usage_budget():
    cb = CircuitBreaker(failure_threshold=2, cooldown_secs=1.0)
    assert cb.state == CircuitState.CLOSED
    assert cb.allow_request() == (True, CircuitState.CLOSED)

    assert cb.record_failure() is False
    assert cb.record_failure() is True  # tripped OPEN
    assert cb.state == CircuitState.OPEN
    assert cb.allow_request()[0] is False

    # Force cooldown elapsed -> HALF_OPEN allows single probe only
    cb._opened_at = 0.0
    assert cb.allow_request() == (True, CircuitState.HALF_OPEN)
    assert cb.allow_request()[0] is False  # second concurrent probe blocked
    assert cb.record_success() is True
    assert cb.state == CircuitState.CLOSED

    budget = UsageBudgetGuard(rpm_limit=2, daily_token_limit=1000)
    assert budget.check_and_consume_request()[0] is True
    assert budget.check_and_consume_request()[0] is True
    assert budget.check_and_consume_request()[0] is False  # RPM hit

    budget.configure(rpm_limit=10, daily_token_limit=1000)
    budget.record_tokens(1200)
    assert budget.check_and_consume_request()[0] is False  # daily token cap hit


async def test_client_critic_role_schema_and_truncation_flag() -> None:
    captured_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = orjson.loads(request.content)
        captured_bodies.append(body)
        if len(captured_bodies) == 1:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": (
                                    '{"veto":true,"confidence":0.88,"risk_multiplier":0.0,'
                                    '"reason_code":"OVERBOUGHT","thesis_falsifiers":["rsi>80"]}'
                                )
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 90, "completion_tokens": 25},
                },
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [
                    {
                        "finish_reason": "length",
                        "message": {"content": '{"veto":false,"conf'},
                    }
                ],
                "usage": {"prompt_tokens": 90, "completion_tokens": 64},
            },
        )

    client = OpenAICompatClient(
        ssrf_policy=SSRFPolicy(),
        transport=httpx.MockTransport(handler),
    )
    try:
        out = await client.complete_decision(
            _provider(response_format_mode="json_schema"),
            system_prompt="critic sys",
            user_prompt="critic usr",
            role=LLMRole.CRITIC,
        )
        assert out.error_class == ErrorClass.NONE
        assert out.is_truncated is False
        assert isinstance(out.payload, CriticDecisionPayload)
        assert out.payload.veto is True
        assert captured_bodies[0]["response_format"]["json_schema"]["name"] == (
            "freqtrade_perps_critic"
        )
        schema_props = captured_bodies[0]["response_format"]["json_schema"]["schema"]["properties"]
        assert "veto" in schema_props

        out_trunc = await client.complete_decision(
            _provider(response_format_mode="json_schema"),
            system_prompt="critic sys",
            user_prompt="critic usr",
            role="critic",
        )
        assert out_trunc.error_class == ErrorClass.THINKING_TRUNCATED
        assert out_trunc.is_truncated is True
    finally:
        await client.aclose()


def test_circuit_breaker_can_allow_is_side_effect_free_and_budget_hydration() -> None:
    cb = CircuitBreaker(failure_threshold=2, cooldown_secs=1.0)
    assert cb.can_allow() is True
    cb.record_failure()
    cb.record_failure()
    assert cb.state == CircuitState.OPEN
    assert cb.can_allow() is False

    # Move into HALF_OPEN: repeated can_allow() must NEVER consume the single probe
    cb._opened_at = 0.0
    assert cb.can_allow() is True
    assert cb.can_allow() is True
    assert cb._half_open_probe_in_flight is False

    # Actual allow_request() claims the probe; subsequent can_allow() returns False
    assert cb.allow_request() == (True, CircuitState.HALF_OPEN)
    assert cb._half_open_probe_in_flight is True
    assert cb.can_allow() is False
    assert cb.record_success() is True
    assert cb.can_allow() is True

    # UsageBudgetGuard hydration must NOT pollute 60s _req_times
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    budget = UsageBudgetGuard(rpm_limit=2, daily_token_limit=5000)
    budget.hydrate_today(requests_used=50, tokens_used=1200, utc_day=today)
    snap = budget.get_usage_snapshot()
    assert snap["today_requests"] == 50
    assert snap["today_tokens"] == 1200
    assert snap["rpm_window_requests"] == 0
    assert snap["daily_token_ratio"] == round(1200 / 5000, 4)

    # Repeated side-effect-free can_consume_request() does not consume RPM slots
    assert budget.can_consume_request() is True
    assert budget.can_consume_request() is True
    assert budget.can_consume_request() is True
    assert budget.get_usage_snapshot()["rpm_window_requests"] == 0
    assert budget.get_usage_snapshot()["today_requests"] == 50

    # Consuming 2 slots hits RPM limit while incrementing today_requests
    assert budget.check_and_consume_request()[0] is True
    assert budget.check_and_consume_request()[0] is True
    assert budget.can_consume_request() is False
    assert budget.get_usage_snapshot()["today_requests"] == 52


@given(
    ops=st.lists(
        st.sampled_from(["can_allow", "allow", "success", "failure", "expire", "reset"]),
        min_size=1,
        max_size=40,
    )
)
def test_circuit_breaker_can_allow_never_mutates_property(ops: list[str]) -> None:
    cb = CircuitBreaker(failure_threshold=2, cooldown_secs=1.0)
    for op in ops:
        if op == "can_allow":
            before = (
                cb._state,
                cb._consecutive_failures,
                cb._opened_at,
                cb._half_open_probe_in_flight,
            )
            cb.can_allow()
            after = (
                cb._state,
                cb._consecutive_failures,
                cb._opened_at,
                cb._half_open_probe_in_flight,
            )
            assert before == after
        elif op == "allow":
            cb.allow_request()
        elif op == "success":
            cb.record_success()
        elif op == "failure":
            cb.record_failure()
        elif op == "expire":
            if cb._opened_at is not None:
                cb._opened_at = 0.0
        elif op == "reset":
            cb.reset()
