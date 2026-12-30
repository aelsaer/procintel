"""What the nightly cycle did, step by step, for the log and the alert.

Each step writes a "started" line and a finished or "FAILED" line with its
duration, so the log shows which step is running and how long each took.
Failures are collected; ``finish()`` writes one summary line and returns
them, and the scheduler e-mails them to the operator (services/alerts/ops_alerts.py).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Callable

logger = logging.getLogger("procintel.scheduler")


@dataclass(frozen=True)
class StepFailure:
    step: str
    error: str


@dataclass
class CycleReport:
    name: str = "daily ingestion cycle"
    clock: Callable[[], float] = time.monotonic
    failures: list[StepFailure] = field(default_factory=list)
    steps_finished: int = 0
    _started_at: float = 0.0
    _step_started: dict[str, float] = field(default_factory=dict)
    _finished: bool = False

    def __post_init__(self) -> None:
        self._started_at = self.clock()
        logger.info("%s: started", self.name, extra={"event": "cycle_started", "cycle": self.name})

    def _duration(self, step: str) -> float | None:
        started = self._step_started.pop(step, None)
        return None if started is None else round(self.clock() - started, 1)

    @staticmethod
    def _took(duration: float | None) -> str:
        return "" if duration is None else f" ({_human(duration)})"

    def start(self, step: str) -> None:
        self._step_started[step] = self.clock()
        logger.info("%s: started", step, extra={"event": "step_started", "step": step})

    def ok(self, step: str, detail: str = "done") -> None:
        duration = self._duration(step)
        self.steps_finished += 1
        logger.info(
            "%s: %s%s",
            step,
            detail,
            self._took(duration),
            extra={"event": "step_finished", "step": step, "duration_s": duration},
        )

    def skipped(self, step: str, reason: str) -> None:
        self._step_started.pop(step, None)
        logger.info(
            "%s: skipped (%s)", step, reason, extra={"event": "step_skipped", "step": step, "reason": reason}
        )

    def note(self, message: str) -> None:
        logger.info("%s", message, extra={"event": "cycle_note"})

    def failed(self, step: str, error: BaseException | str) -> None:
        text = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
        duration = self._duration(step)
        self.failures.append(StepFailure(step=step, error=text))
        logger.error(
            "%s: FAILED -> %s%s",
            step,
            text,
            self._took(duration),
            extra={"event": "step_failed", "step": step, "error": text, "duration_s": duration},
        )

    def running_steps(self) -> list[str]:
        """Steps started and not yet finished, oldest first."""
        return sorted(self._step_started, key=self._step_started.__getitem__)

    @property
    def elapsed_seconds(self) -> float:
        return self.clock() - self._started_at

    def finish(self) -> list[StepFailure]:
        if self._finished:
            return self.failures
        self._finished = True
        elapsed = round(self.elapsed_seconds, 1)
        if self.failures:
            names = ", ".join(failure.step for failure in self.failures)
            logger.error(
                "%s: finished in %s with %d failed step(s): %s",
                self.name,
                _human(elapsed),
                len(self.failures),
                names,
                extra={
                    "event": "cycle_finished",
                    "cycle": self.name,
                    "duration_s": elapsed,
                    "failed_steps": [failure.step for failure in self.failures],
                },
            )
        else:
            logger.info(
                "%s: finished in %s, no step failed",
                self.name,
                _human(elapsed),
                extra={"event": "cycle_finished", "cycle": self.name, "duration_s": elapsed, "failed_steps": []},
            )
        return self.failures

    def alert_text(self) -> tuple[str, str]:
        count = len(self.failures)
        subject = f"ProcIntel nightly update: {count} step{'s' if count != 1 else ''} failed"
        lines = [
            f"The {self.name} finished after {_human(self.elapsed_seconds)}.",
            f"{count} of {self.steps_finished + count} reported steps failed:",
            "",
        ]
        lines += [f"- {failure.step}: {failure.error}" for failure in self.failures]
        lines += [
            "",
            "Steps that failed retry at the next nightly run. A source's missing days are",
            "fetched again from its last successful date.",
            "Details: docker logs docker-ingestion-scheduler-1",
        ]
        return subject, "\n".join(lines)


def _human(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(int(round(seconds)), 60)
    if minutes < 60:
        return f"{minutes} min {rest} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min"


class ProgressTicker:
    """Writes a progress line at most every ``interval_seconds`` during a long loop."""

    def __init__(
        self,
        label: str,
        *,
        interval_seconds: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        log: logging.Logger | None = None,
    ) -> None:
        self.label = label
        self.interval_seconds = interval_seconds
        self._clock = clock
        self._log = log or logger
        self._started = clock()
        self._last = self._started

    def tick(self, **counts: object) -> bool:
        now = self._clock()
        if now - self._last < self.interval_seconds:
            return False
        self._last = now
        summary = " ".join(f"{key}={value}" for key, value in counts.items())
        self._log.info(
            "%s: still running after %s: %s",
            self.label,
            _human(now - self._started),
            summary,
            extra={"event": "step_progress", "step": self.label, "elapsed_s": round(now - self._started, 1), **{
                f"count_{key}": value for key, value in counts.items() if isinstance(value, (int, float))
            }},
        )
        return True
