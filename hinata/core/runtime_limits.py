"""Request-scoped limits shared across inference, plans and compound children.

These are cooperative process limits, not OS memory or thread isolation.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from functools import wraps
import threading
from typing import Any

from hinata.core.errors import BudgetTracker, ClassifiedError, ErrorCategory
from hinata.core.types import AssistantResponse

CURRENT_BUDGET: ContextVar[BudgetTracker | None] = ContextVar("hinata_budget", default=None)
MODEL_RESERVED: ContextVar[bool] = ContextVar("hinata_model_reserved", default=False)
MODEL_DEADLINE: ContextVar[float | None] = ContextVar("hinata_model_deadline", default=None)
NODE_TIMEOUT: ContextVar[float | None] = ContextVar("hinata_node_timeout", default=None)


class GlobalConcurrencyLimiter:
    """Machine-wide cooperative concurrency cap shared by DAG waves, compound jobs, and specialists."""

    def __init__(self, max_slots: int = 4) -> None:
        self.max_slots = max(1, min(max_slots, 16))
        self._sem = threading.BoundedSemaphore(self.max_slots)
        self._lock = threading.Lock()
        self._active = 0

    @contextmanager
    def acquire_slot(self, timeout: float = 30.0) -> Iterator[None]:
        ok = self._sem.acquire(timeout=max(0.01, timeout))
        if not ok:
            raise ClassifiedError(
                ErrorCategory.RESOURCE,
                "ERR_CONCURRENCY_LIMIT",
                f"Machine-wide concurrency cap ({self.max_slots}) reached; retry shortly.",
                retryable=True,
            )
        with self._lock:
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active = max(0, self._active - 1)
            self._sem.release()

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {"max_slots": self.max_slots, "active_slots": self._active}


def bounded_operation(function: Any) -> Any:
    @wraps(function)
    def run(self: Any, *args: Any, **kwargs: Any) -> AssistantResponse:
        supplied = kwargs.pop("budget_tracker", None)
        inherited = CURRENT_BUDGET.get()
        budget = inherited or supplied or BudgetTracker(replace(self.default_budget))
        acquired = False
        context = CURRENT_BUDGET.set(budget)
        try:
            if inherited is None:
                acquired = self._operation_lock.acquire(timeout=budget.remaining_seconds())
                if not acquired:
                    return AssistantResponse("Another request is still active; retry after it finishes.", False, "blocked")
            budget.check_limits()
            return function(self, *args, **kwargs)
        except ClassifiedError as exc:
            return AssistantResponse(str(exc), False, "cancelled" if exc.code == "ERR_CANCELLED" else "blocked",
                                     data={"error_code": exc.code, "usage": budget.snapshot()})
        finally:
            CURRENT_BUDGET.reset(context)
            if acquired:
                self._operation_lock.release()
    return run


def node_limits(function: Any) -> Any:
    @wraps(function)
    def run(self: Any, node: Any, *args: Any, **kwargs: Any) -> Any:
        context = NODE_TIMEOUT.set(node.timeout_seconds)
        try:
            return function(self, node, *args, **kwargs)
        finally:
            NODE_TIMEOUT.reset(context)
    return run
