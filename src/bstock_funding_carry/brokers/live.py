"""Live broker protected by paper, approval, digest, and sizing gates."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from bstock_funding_carry.models import OrderIntent, OrderResult


class LiveOrderClient(Protocol):
    """Narrow signed-order client used by the guarded broker."""

    def submit_ioc(self, intent: OrderIntent) -> OrderResult: ...

    def lookup_order(self, intent: OrderIntent) -> OrderResult | None: ...

    def cancel_order(self, intent: OrderIntent) -> OrderResult: ...


@dataclass(frozen=True, slots=True)
class LiveGateStatus:
    """Evidence checked immediately before one live order submission."""

    paper_passed: bool
    approval_present: bool
    code_digest_matches: bool
    config_digest_matches: bool
    live_limits_passed: bool
    canary_promoted: bool
    reason: str | None = None

    @property
    def allowed(self) -> bool:
        return all(
            (
                self.paper_passed,
                self.approval_present,
                self.code_digest_matches,
                self.config_digest_matches,
                self.live_limits_passed,
            )
        )

    @property
    def blockers(self) -> tuple[str, ...]:
        checks = (
            (self.paper_passed, "paper acceptance has not passed"),
            (self.approval_present, "live approval is absent"),
            (self.code_digest_matches, "code digest does not match approval"),
            (self.config_digest_matches, "config digest does not match approval"),
            (self.live_limits_passed, "canary or promoted live limits are exceeded"),
        )
        blockers = [message for passed, message in checks if not passed]
        if self.reason:
            blockers.append(self.reason)
        return tuple(blockers)


GateProvider = Callable[[OrderIntent], LiveGateStatus]


class LiveBroker:
    """Route live orders only while every cryptographic and sizing gate passes."""

    def __init__(self, client: LiveOrderClient, gate_provider: GateProvider) -> None:
        self._client = client
        self._gate_provider = gate_provider
        self._intents: dict[str, OrderIntent] = {}

    def submit_ioc(self, intent: OrderIntent) -> OrderResult:
        gate = self._gate_provider(intent)
        if not gate.allowed:
            details = "; ".join(gate.blockers)
            raise PermissionError(f"live order blocked: {details}")
        self._intents[intent.client_order_id] = intent
        return self._client.submit_ioc(intent)

    def lookup_order(self, client_order_id: str) -> OrderResult | None:
        intent = self._known_intent(client_order_id)
        return self._client.lookup_order(intent)

    def cancel_order(self, client_order_id: str) -> OrderResult:
        intent = self._known_intent(client_order_id)
        return self._client.cancel_order(intent)

    def register_intent(self, intent: OrderIntent) -> None:
        """Restore a persisted intent before startup reconciliation."""

        existing = self._intents.get(intent.client_order_id)
        if existing is not None and existing != intent:
            raise ValueError(f"conflicting live intent: {intent.client_order_id}")
        self._intents[intent.client_order_id] = intent

    def _known_intent(self, client_order_id: str) -> OrderIntent:
        try:
            return self._intents[client_order_id]
        except KeyError as exc:
            raise LookupError(f"unknown live client order ID: {client_order_id}") from exc
