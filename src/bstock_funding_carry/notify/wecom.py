"""Bounded, secret-safe Enterprise WeChat webhook notifications."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol, cast


class HttpResponse(Protocol):
    """Minimal response surface returned by urllib."""

    def read(self) -> bytes: ...

    def __enter__(self) -> HttpResponse: ...

    def __exit__(self, *args: object) -> None: ...


OpenUrl = Callable[[urllib.request.Request, float], HttpResponse]


@dataclass(frozen=True, slots=True)
class NotificationResult:
    """Non-throwing notification delivery evidence."""

    delivered: bool
    attempts: int
    reason: str | None = None


class WeComNotifier:
    """Send markdown alerts without logging or returning the secret webhook URL."""

    def __init__(
        self,
        webhook_url: str,
        *,
        attempts: int = 3,
        timeout_seconds: float = 5.0,
        opener: OpenUrl | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = lambda: 0.0,
    ) -> None:
        if not webhook_url.startswith("https://"):
            raise ValueError("WeCom webhook must use HTTPS")
        if attempts < 1 or timeout_seconds <= 0:
            raise ValueError("notification retry settings are invalid")
        self._webhook_url = webhook_url
        self._attempts = attempts
        self._timeout = timeout_seconds
        self._opener = opener or _open_url
        self._sleeper = sleeper
        self._jitter = jitter

    def __repr__(self) -> str:
        return (
            "WeComNotifier(webhook_url='<redacted>', "
            f"attempts={self._attempts}, timeout_seconds={self._timeout})"
        )

    def send(self, content: str) -> NotificationResult:
        """Return delivery status; failure never raises into the trading path."""

        if not content.strip():
            return NotificationResult(False, 0, "notification content is empty")
        payload = json.dumps(
            {"msgtype": "markdown", "markdown": {"content": content}},
            separators=(",", ":"),
        ).encode()
        request = urllib.request.Request(
            self._webhook_url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        last_reason = "unknown notification failure"
        for attempt in range(1, self._attempts + 1):
            try:
                with self._opener(request, self._timeout) as response:
                    result = cast(object, json.loads(response.read().decode("utf-8")))
                if isinstance(result, dict) and result.get("errcode") == 0:
                    return NotificationResult(True, attempt)
                last_reason = "WeCom returned a non-zero error code"
            except (OSError, TimeoutError, urllib.error.URLError, ValueError, json.JSONDecodeError):
                last_reason = "WeCom delivery failed"
            if attempt < self._attempts:
                self._sleeper(min(2 ** (attempt - 1) + max(0.0, self._jitter()), 5.0))
        return NotificationResult(False, self._attempts, last_reason)


def _open_url(request: urllib.request.Request, timeout: float) -> HttpResponse:
    return cast(HttpResponse, urllib.request.urlopen(request, timeout=timeout))
