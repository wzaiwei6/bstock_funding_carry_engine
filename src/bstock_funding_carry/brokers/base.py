"""Shared execution broker protocol and unknown-outcome error."""

from __future__ import annotations

from typing import Protocol

from bstock_funding_carry.models import OrderIntent, OrderResult


class OrderOutcomeUnknown(RuntimeError):
    """An order call timed out and must be reconciled before retry."""


class Broker(Protocol):
    """Common paper/live IOC execution interface."""

    def submit_ioc(self, intent: OrderIntent) -> OrderResult: ...

    def lookup_order(self, client_order_id: str) -> OrderResult | None: ...

    def cancel_order(self, client_order_id: str) -> OrderResult: ...

