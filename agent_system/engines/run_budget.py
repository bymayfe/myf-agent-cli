"""
run_budget.py — Koşu başına LLM çağrısı ve süre bütçesi (tek paylaşılan sayaç).

pipeline (main.py) ve fix_engine her call_llm öncesi `run_budget.charge()` çağırır.
start() çağrılmadıysa limit yoktur (CLI dışı kullanımlar etkilenmez).
"""

from __future__ import annotations
import threading
import time
from typing import Optional

DEFAULT_MAX_LLM_CALLS = 80
DEFAULT_MAX_MINUTES = 45


class BudgetExceeded(RuntimeError):
    """Koşu bütçesi (çağrı sayısı veya süre) aşıldı."""


class RunBudget:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.max_calls: Optional[int] = None
        self.max_minutes: Optional[float] = None
        self.calls = 0
        self._t0 = 0.0
        self.active = False

    def start(self, max_calls: int = DEFAULT_MAX_LLM_CALLS, max_minutes: float = DEFAULT_MAX_MINUTES) -> None:
        with self._lock:
            self.max_calls = int(max_calls) if max_calls and int(max_calls) > 0 else None
            self.max_minutes = float(max_minutes) if max_minutes and float(max_minutes) > 0 else None
            self.calls = 0
            self._t0 = time.monotonic()
            self.active = True

    def stop(self) -> None:
        with self._lock:
            self.active = False

    def elapsed_minutes(self) -> float:
        return (time.monotonic() - self._t0) / 60.0 if self.active else 0.0

    def exceeded(self) -> str:
        """Aşıldıysa nedenini (Türkçe), aşılmadıysa '' döner."""
        if not self.active:
            return ""
        if self.max_calls is not None and self.calls >= self.max_calls:
            return f"LLM çağrı bütçesi doldu ({self.calls}/{self.max_calls})"
        if self.max_minutes is not None and self.elapsed_minutes() >= self.max_minutes:
            return f"süre bütçesi doldu ({self.elapsed_minutes():.1f}/{self.max_minutes:g} dk)"
        return ""

    def charge(self) -> None:
        """Bir call_llm öncesi çağrılır: bütçe doluysa BudgetExceeded, değilse sayacı artırır."""
        # Engine kosusunda iptal istendiyse LLM cagrisindan ONCE dur (cooperative cancel).
        try:
            from event_bus import check_cancel
            check_cancel()
        except ImportError:
            pass
        with self._lock:
            reason = self.exceeded()
            if reason:
                raise BudgetExceeded(reason)
            self.calls += 1
            calls, max_calls, max_min = self.calls, self.max_calls, self.max_minutes
            minutes = self.elapsed_minutes()
        # Engine olayi: her charge sonrasi butce durumu (baglam yoksa sessizce atilir)
        try:
            from event_bus import emit
            emit("budget", llm_calls=calls, max_llm_calls=max_calls,
                 minutes=round(minutes, 2), max_minutes=max_min)
        except ImportError:
            pass


run_budget = RunBudget()
