from __future__ import annotations

import json
import urllib.error
import urllib.request

from bstock_funding_carry.notify.wecom import WeComNotifier


class FakeResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def read(self) -> bytes:
        return json.dumps(self.payload).encode()

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_successful_notification_is_json_and_secret_safe() -> None:
    requests: list[urllib.request.Request] = []

    def open_url(request: urllib.request.Request, timeout: float) -> FakeResponse:
        assert timeout == 1
        requests.append(request)
        return FakeResponse({"errcode": 0})

    notifier = WeComNotifier(
        "https://example.invalid/cgi-bin/webhook/send?key=secret",
        timeout_seconds=1,
        opener=open_url,
    )
    result = notifier.send("risk tier changed")
    assert result.delivered
    assert requests[0].data is not None
    assert b"risk tier changed" in requests[0].data
    assert "secret" not in repr(notifier)


def test_notification_failure_retries_and_never_raises() -> None:
    attempts = 0
    delays: list[float] = []

    def open_url(request: urllib.request.Request, timeout: float) -> FakeResponse:
        nonlocal attempts
        del request, timeout
        attempts += 1
        raise urllib.error.URLError("secret URL must not escape")

    result = WeComNotifier(
        "https://example.invalid/webhook?key=secret",
        attempts=3,
        opener=open_url,
        sleeper=delays.append,
    ).send("exit required")
    assert not result.delivered
    assert attempts == 3
    assert delays == [1.0, 2.0]
    assert "secret" not in (result.reason or "")


def test_empty_notification_does_not_call_network() -> None:
    notifier = WeComNotifier(
        "https://example.invalid/webhook",
        opener=lambda request, timeout: FakeResponse({"errcode": 0}),
    )
    result = notifier.send(" ")
    assert not result.delivered and result.attempts == 0
