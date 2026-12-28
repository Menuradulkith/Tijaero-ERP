"""The daily digest check (2026-12-28): the "already ran today" query works and the digests go out once a day."""
from datetime import timedelta

import pytest

from app.modules.notifications import alerts, scheduler
from app.modules.notifications.models import Notification

DIGESTS = ("run_low_stock_digest", "run_outstanding_payments_digest", "run_material_shortage_digest")


@pytest.fixture
def sent(db, monkeypatch):
    """Run the scheduler inside the test transaction; the digests only record that they were called."""
    calls = []
    monkeypatch.setattr("app.db.session.SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    for name in DIGESTS:
        monkeypatch.setattr(alerts, name, lambda name=name: calls.append(name))
    _markers(db).delete(synchronize_session=False)
    return calls


def _markers(db):
    return db.query(Notification).filter(Notification.extra_data["digest"].as_string() == "daily-check")


def test_digests_run_once_a_day(db, sent):
    assert scheduler.run_due_digests() is True
    assert sent == list(DIGESTS)
    assert _markers(db).count() == 1
    assert scheduler.run_due_digests() is False
    assert sent == list(DIGESTS) and _markers(db).count() == 1


def test_digests_run_again_the_next_day(db, sent):
    assert scheduler.run_due_digests() is True
    marker = _markers(db).one()
    marker.created_date = marker.created_date - timedelta(days=1)
    db.flush()
    assert scheduler.run_due_digests() is True
    assert len(sent) == 2 * len(DIGESTS)


def test_other_notifications_today_do_not_count(db, sent):
    db.add(Notification(title="x", message="x", notification_type="info", category="system",
                        extra_data={"digest": "daily"}))
    db.add(Notification(title="y", message="y", notification_type="info", category="system"))
    db.flush()
    assert scheduler.run_due_digests() is True
