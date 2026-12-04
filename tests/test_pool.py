import threading
import time

import pytest

from app.pool import BASE_PORT, SlotPool, container_available, parse_slots


class FakeAvailability:
    """Stand-in for the docker probe: no Docker needed."""

    def __init__(self, *slots: int) -> None:
        self.running = set(slots)
        self.calls: list[int] = []

    def __call__(self, slot: int) -> bool:
        self.calls.append(slot)
        return slot in self.running

    def drop(self, slot: int) -> None:
        self.running.discard(slot)


def make_pool(*running: int, slots=(0, 1), **kwargs) -> tuple[SlotPool, FakeAvailability]:
    fake = FakeAvailability(*running)
    return SlotPool(list(slots), availability=fake, poll=0.02, **kwargs), fake


def test_parse_slots_defaults_dedup_and_blank():
    assert parse_slots() == [0, 1]
    assert parse_slots(" 1 , 0 ,1 ") == [1, 0]
    assert parse_slots("2,,3") == [2, 3]
    with pytest.raises(ValueError):
        parse_slots("")
    with pytest.raises(ValueError):
        parse_slots("-1")


def test_pool_reads_ff_slots_env(monkeypatch):
    monkeypatch.setenv("FF_SLOTS", "1")
    pool = SlotPool(availability=FakeAvailability(1), poll=0.02)
    assert pool.slots == (1,)
    assert pool.cdp_url(1) == "http://127.0.0.1:9331"
    assert pool.acquire(timeout=0) == 1


def test_acquire_skips_unavailable_slot():
    pool, _ = make_pool(1)
    assert pool.acquire(timeout=0) == 1
    status = {row["slot"]: row for row in pool.status()}
    assert status[0]["available"] is False
    assert status[0]["busy"] is False
    assert status[1]["available"] is True
    assert status[1]["busy"] is True


def test_acquire_returns_none_when_all_busy():
    pool, _ = make_pool(0, 1)
    first = pool.acquire(timeout=0)
    second = pool.acquire(timeout=0)
    assert {first, second} == {0, 1}
    started = time.monotonic()
    assert pool.acquire(timeout=0.15) is None
    assert time.monotonic() - started < 1.0


def test_acquire_returns_none_when_nothing_running():
    pool, _ = make_pool()
    assert pool.acquire(timeout=0.05) is None


def test_release_frees_slot_for_reacquire():
    pool, _ = make_pool(0, 1)
    slot = pool.acquire(timeout=0)
    pool.release(slot)
    again = pool.acquire(timeout=0)
    assert again in (0, 1)
    busy = {r["slot"] for r in pool.status() if r["busy"]}
    assert busy == {again}


def test_release_is_idempotent_for_free_slot():
    pool, _ = make_pool(0, 1)
    pool.release(1)
    pool.release(1)
    assert pool.acquire(timeout=0) in (0, 1)


def test_release_and_cdp_url_reject_unknown_slot():
    pool, _ = make_pool(0, 1)
    with pytest.raises(ValueError):
        pool.release(5)
    with pytest.raises(ValueError):
        pool.cdp_url(5)
    with pytest.raises(ValueError):
        pool.port(5)


def test_status_shape_and_endpoints():
    pool, _ = make_pool(0, 1)
    rows = pool.status()
    assert [r["slot"] for r in rows] == [0, 1]
    assert [r["port"] for r in rows] == [BASE_PORT, BASE_PORT + 1]
    assert [r["cdp"] for r in rows] == [
        "http://127.0.0.1:9330",
        "http://127.0.0.1:9331",
    ]
    for row in rows:
        assert set(row) == {"slot", "port", "busy", "cdp", "available"}
        assert row["busy"] is False


def test_acquire_drops_busy_slot_that_disappeared():
    pool, fake = make_pool(0)
    assert pool.acquire(timeout=0) == 0
    fake.drop(0)
    assert pool.acquire(timeout=0.05) is None
    assert pool.status()[0]["busy"] is False
    assert pool.status()[0]["available"] is False


def test_acquire_waits_for_release_from_other_thread():
    pool, _ = make_pool(0)
    assert pool.acquire(timeout=0) == 0

    def release_later():
        time.sleep(0.1)
        pool.release(0)

    worker = threading.Thread(target=release_later)
    worker.start()
    assert pool.acquire(timeout=2) == 0
    worker.join()


def test_acquire_is_thread_safe():
    pool, _ = make_pool(0, 1)
    held: list[int | None] = []
    lock = threading.Lock()

    def worker():
        slot = pool.acquire(timeout=3)
        with lock:
            held.append(slot)
        time.sleep(0.05)
        pool.release(slot)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(s for s in held if s is not None) == [0, 0, 0, 1, 1, 1]


def test_container_available_without_docker():
    assert container_available(0, docker="/nonexistent/docker") is False
