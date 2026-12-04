"""Slot pool: hand out isolated browser containers (ff-slot<N>) to callers.

Each slot is a separate container with its own CDP endpoint on
127.0.0.1:933<N>.  Availability is normally probed with ``docker inspect``;
tests inject a fake probe so no Docker is required.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterable

DEFAULT_SLOTS = "0,1"
BASE_PORT = 9330
CONTAINER_PREFIX = "ff-slot"
DOCKER = os.getenv("FF_DOCKER", "docker")


def parse_slots(raw: str | None = None) -> list[int]:
    """Parse a comma separated slot list, dropping blanks and duplicates."""
    raw = DEFAULT_SLOTS if raw is None else raw
    slots: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        slot = int(part)
        if slot < 0:
            raise ValueError(f"slot must be >= 0: {slot}")
        if slot not in slots:
            slots.append(slot)
    if not slots:
        raise ValueError("no slots configured")
    return slots


def container_available(
    slot: int,
    *,
    docker: str = DOCKER,
    container_prefix: str = CONTAINER_PREFIX,
) -> bool:
    """True only if ff-slot<slot> exists and is running."""
    try:
        res = subprocess.run(
            [docker, "inspect", "-f", "{{.State.Running}}", f"{container_prefix}{slot}"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0 and res.stdout.strip().lower() == "true"


class SlotPool:
    """Thread-safe allocator for a fixed set of browser slots."""

    POLL = 0.25

    def __init__(
        self,
        slots: str | Iterable[int] | None = None,
        *,
        base_port: int = BASE_PORT,
        availability: Callable[[int], bool] | None = None,
        poll: float = POLL,
    ) -> None:
        if slots is None:
            slots = os.getenv("FF_SLOTS", DEFAULT_SLOTS)
        if isinstance(slots, str):
            self._slots = parse_slots(slots)
        else:
            self._slots = parse_slots(",".join(str(s) for s in slots))
        self._base_port = int(base_port)
        self._available_fn = availability or container_available
        self._poll = max(0.01, float(poll))
        self._cond = threading.Condition(threading.Lock())
        self._busy: set[int] = set()

    @property
    def slots(self) -> tuple[int, ...]:
        return tuple(self._slots)

    def port(self, slot: int) -> int:
        self._check(slot)
        return self._base_port + slot

    def cdp_url(self, slot: int) -> str:
        return f"http://127.0.0.1:{self.port(slot)}"

    def available(self, slot: int) -> bool:
        if slot not in self._slots:
            return False
        return bool(self._available_fn(slot))

    def acquire(self, timeout: float = 30) -> int | None:
        """Return a free, running slot, or None once timeout expires."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while True:
                for slot in list(self._busy):
                    if not self._available_fn(slot):
                        self._busy.discard(slot)
                for slot in self._slots:
                    if slot not in self._busy and self._available_fn(slot):
                        self._busy.add(slot)
                        return slot
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(min(remaining, self._poll))

    def release(self, slot: int) -> None:
        self._check(slot)
        with self._cond:
            self._busy.discard(slot)
            self._cond.notify_all()

    def status(self) -> list[dict]:
        with self._cond:
            busy = set(self._busy)
        return [
            {
                "slot": slot,
                "port": self.port(slot),
                "busy": slot in busy,
                "cdp": self.cdp_url(slot),
                "available": self._available_fn(slot),
            }
            for slot in self._slots
        ]

    def _check(self, slot: int) -> None:
        if slot not in self._slots:
            raise ValueError(f"slot {slot} is not in pool {self._slots}")
