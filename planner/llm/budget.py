"""Money accounting that stays correct under parallel load.

Reserve-then-settle: before a model call we reserve its worst-case cost
(conservative input-token estimate + max_tokens of output at the model's
prices). The reservation is checked against BOTH the request's cap and the
service-wide budget under one lock, so concurrent requests cannot jointly
overspend. After the call the reservation is replaced by the actual cost.

All counters are mutated under a threading.Lock (cheap, and safe even if a
caller runs in a thread pool).
"""
from __future__ import annotations

import json
import math
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path

from planner.config import ModelSpec
from planner.errors import BudgetExhausted, RequestBudgetExceeded

CHARS_PER_TOKEN_CONSERVATIVE = 2.5  # real ratio for English is ~4; lower = safer upper bound
PER_MESSAGE_OVERHEAD_TOKENS = 8


def estimate_tokens(text: str) -> int:
    non_ascii = sum(1 for ch in text if ord(ch) > 127)  # Hindi etc.: up to ~3 tokens per character
    return math.ceil((len(text) - non_ascii) / CHARS_PER_TOKEN_CONSERVATIVE) + 3 * non_ascii


def estimate_input_tokens(message_texts: list[str]) -> int:
    return sum(estimate_tokens(t) + PER_MESSAGE_OVERHEAD_TOKENS for t in message_texts) + 16


@dataclass
class Totals:
    spent_usd: float = 0.0
    reserved_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0


class BudgetLedger:
    """The service-wide (or optimize-run-wide) budget."""

    def __init__(self, total_usd: float, persist_path: Path | None = None):
        self.total_usd = total_usd
        self.persist_path = persist_path
        self._lock = threading.Lock()
        self.t = Totals()
        if persist_path and persist_path.exists():
            try:
                saved = json.loads(persist_path.read_text())
                self.t.spent_usd = float(saved.get("spent_usd", 0))
                self.t.input_tokens = int(saved.get("input_tokens", 0))
                self.t.output_tokens = int(saved.get("output_tokens", 0))
                self.t.calls = int(saved.get("calls", 0))
            except (ValueError, OSError):
                pass

    @property
    def remaining_usd(self) -> float:
        with self._lock:
            return self.total_usd - self.t.spent_usd - self.t.reserved_usd

    def snapshot(self) -> dict:
        with self._lock:
            return {"total_budget_usd": self.total_usd, "spent_usd": round(self.t.spent_usd, 8),
                    "reserved_usd": round(self.t.reserved_usd, 8),
                    "remaining_usd": round(self.total_usd - self.t.spent_usd - self.t.reserved_usd, 8),
                    "input_tokens": self.t.input_tokens, "output_tokens": self.t.output_tokens,
                    "calls": self.t.calls}

    def _persist_locked(self) -> None:
        if not self.persist_path:
            return
        self.persist_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.persist_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"spent_usd": self.t.spent_usd, "input_tokens": self.t.input_tokens,
                                   "output_tokens": self.t.output_tokens, "calls": self.t.calls}))
        os.replace(tmp, self.persist_path)


@dataclass
class Reservation:
    amount: float
    model: ModelSpec
    est_input_tokens: int
    max_output_tokens: int
    settled: bool = False


@dataclass
class RequestBudget:
    """One request's cap, linked to the global ledger."""

    ledger: BudgetLedger
    cap_usd: float | None  # None = no per-request cap
    spent_usd: float = 0.0
    reserved_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def reserve(self, model: ModelSpec, est_input_tokens: int, max_output_tokens: int) -> Reservation:
        amount = model.cost(est_input_tokens, max_output_tokens)
        g = self.ledger
        with self._lock, g._lock:  # always this order -> no deadlock
            if self.cap_usd is not None and self.spent_usd + self.reserved_usd + amount > self.cap_usd + 1e-12:
                raise RequestBudgetExceeded(
                    f"next call to {model.id} could cost up to ${amount:.5f}; request has spent "
                    f"${self.spent_usd:.5f} of its ${self.cap_usd:.5f} cap")
            if g.t.spent_usd + g.t.reserved_usd + amount > g.total_usd + 1e-12:
                raise BudgetExhausted(
                    f"total budget ${g.total_usd:.2f} would be crossed (spent ${g.t.spent_usd:.4f}, "
                    f"in flight ${g.t.reserved_usd:.4f}, this call up to ${amount:.5f})")
            self.reserved_usd += amount
            g.t.reserved_usd += amount
        return Reservation(amount, model, est_input_tokens, max_output_tokens)

    def settle(self, r: Reservation, input_tokens: int, output_tokens: int) -> float:
        """Replace the reservation by the actual cost. Returns the cost charged."""
        cost = r.model.cost(input_tokens, output_tokens)
        g = self.ledger
        with self._lock, g._lock:
            if r.settled:
                return 0.0
            r.settled = True
            self.reserved_usd -= r.amount
            g.t.reserved_usd -= r.amount
            self.spent_usd += cost
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            g.t.spent_usd += cost
            g.t.input_tokens += input_tokens
            g.t.output_tokens += output_tokens
            g.t.calls += 1
            g._persist_locked()
        return cost

    def release(self, r: Reservation) -> None:
        """The call never reached the provider or was rejected without billing."""
        g = self.ledger
        with self._lock, g._lock:
            if r.settled:
                return
            r.settled = True
            self.reserved_usd -= r.amount
            g.t.reserved_usd -= r.amount

    def charge_worst_case(self, r: Reservation) -> float:
        """A timed-out call may still be billed by the provider: assume the worst."""
        return self.settle(r, r.est_input_tokens, r.max_output_tokens)
