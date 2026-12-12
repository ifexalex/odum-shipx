"""Unit-test fixtures isolating pure unit tests from live Postgres lookups."""

import pytest


@pytest.fixture(autouse=True)
def _default_open_accounting_period(monkeypatch: pytest.MonkeyPatch) -> None:
    """Treat accounting periods as open by default in pure repo-mocked unit tests.

    Tests that explicitly verify period-close enforcement patch
    ``shared.period_lock._is_period_closed`` or ``shared.period_lock.execute_with_tenant``
    themselves, and ``tests/db/`` exercises the real PostgreSQL query end-to-end.
    """
    monkeypatch.setattr("shared.period_lock._is_period_closed", lambda _tid, _y, _m: False)
