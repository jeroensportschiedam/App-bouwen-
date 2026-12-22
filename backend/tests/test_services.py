"""Regels van het ledenbeheer (app/services.py)."""
from datetime import date, datetime, timedelta

import pytest

from app import integrations, models as m
from app import services as svc
from app.clock import add_months, day_start, to_local, to_utc
from app.errors import InsufficientCreditError, LateCancellationError, RuleError, SessionFullError

NOW = datetime(2026, 1, 10, 8, 0)
TODAY = date(2026, 1, 10)
CLUB, PT = m.SessionType.CLUB, m.SessionType.PT


def member(db, name="Lid", **kw):
    c = m.Customer(name=name, membership_type=CLUB, status=m.CustomerStatus.ACTIVE, **kw)
    db.add(c)
    db.commit()
    return c


def product(db, **kw):
    p = m.Product(**({"name": "Club", "kind": "MEMBERSHIP", "price_cents": 5000, "club_credits": 4} | kw))
    db.add(p)
    db.commit()
    return p


def lesson(db, start=NOW + timedelta(days=3), capacity=1, kind=CLUB):
    a = m.Activity(name="Les", session_type=kind, capacity=capacity)
    t = m.Trainer(name="T")
    db.add_all([a, t])
    db.flush()
    s = svc.create_session(db, activity_id=a.id, start=start, capacity=capacity, trainer_id=t.id)
    db.commit()
    return s


def credit(db, c, n=1, kind=CLUB, days=60):
    # granted_at is de echte klok, maar geldigheid hangt alleen aan expires_at
    svc._add_credits(db, c.id, kind, n, NOW + timedelta(days=days))
    db.commit()


def valid(db, c, now=NOW):
    return len(svc.biz.get_valid_credits(db, c.id, now=now))


def start(db, c, p, day=TODAY, **kw):
    return svc.start_membership(db, customer_id=c.id, product_id=p.id, start=day, today=kw.pop("today", day), **kw)


def invoices(db):
    return db.query(m.Invoice).order_by(m.Invoice.id).all()


# --- facturatie

def test_periods_do_not_drift_and_billing_is_idempotent(db):
    c = member(db)
    start(db, c, product(db), date(2026, 1, 31))
    for _ in range(3):
        svc.run_billing(db, date(2026, 3, 31))
    assert [i.description.split("(")[1][:-1] for i in invoices(db)] == [
        "31-01-2026 t/m 27-02-2026", "28-02-2026 t/m 30-03-2026", "31-03-2026 t/m 29-04-2026"]
    assert [i.number for i in invoices(db)] == ["2026-00001", "2026-00002", "2026-00003"]


def test_combined_product_grants_both_kinds(db):
    c = member(db)
    start(db, c, product(db, club_credits=4, pt_credits=2))
    assert len(svc.biz.get_valid_credits(db, c.id, CLUB, NOW)) == 4
    assert len(svc.biz.get_valid_credits(db, c.id, PT, NOW)) == 2


def test_old_billing_date_is_refused(db):
    with pytest.raises(RuleError):
        start(db, member(db), product(db), date(2025, 1, 1), today=TODAY)


def test_cancel_respects_minimum_term_then_notice(db):
    c = member(db)
    ms = start(db, c, product(db, min_term_months=3, notice_months=1))
    assert svc.cancellation_date(ms, TODAY) == date(2026, 4, 10)
    assert svc.cancellation_date(ms, date(2026, 6, 1)) == date(2026, 7, 1)
    svc.cancel_membership(db, ms.id, today=TODAY)
    svc.run_billing(db, date(2026, 5, 1))
    assert len(invoices(db)) == 3
    assert ms.status == "ENDED" and c.status == m.CustomerStatus.INACTIVE


def test_pause_without_billing_restarts_period_on_resume(db):
    c = member(db)
    ms = start(db, c, product(db))
    svc.pause_membership(db, ms.id, date(2026, 3, 1), True, today=date(2026, 1, 20))
    svc.run_billing(db, date(2026, 2, 20))
    assert len(invoices(db)) == 1
    svc.run_billing(db, date(2026, 3, 1))
    assert len(invoices(db)) == 2 and ms.status == "ACTIVE" and svc.next_billing(ms) == date(2026, 4, 1)


def test_pause_with_billing_invoices_without_credits(db):
    c = member(db)
    ms = start(db, c, product(db))
    svc.pause_membership(db, ms.id, None, False, today=date(2026, 1, 20))
    svc.run_billing(db, date(2026, 2, 10))
    assert len(invoices(db)) == 2
    assert valid(db, c, day_start(date(2026, 2, 11))) == 0


def test_change_takes_effect_next_period(db):
    ms = start(db, member(db), product(db))
    svc.change_membership(db, ms.id, product(db, name="Groot", price_cents=9000, interval="FOUR_WEEKS").id)
    svc.run_billing(db, date(2026, 2, 10))
    assert [i.total_cents for i in invoices(db)] == [5000, 9000]
    assert svc.next_billing(ms) == date(2026, 3, 10)


def test_app_purchase_is_delivered_once_after_payment(db):
    c = member(db)
    inv = svc.sell(db, customer_id=c.id, product_id=product(db, kind="PACK", club_credits=10).id, today=TODAY, in_app=True)
    assert valid(db, c) == 0
    with pytest.raises(RuleError):
        svc.sell(db, customer_id=c.id, product_id=inv.product_id, today=TODAY, in_app=True)
    svc.mark_paid(db, inv.id, "pin", TODAY)
    svc.mark_failed(db, inv.id, "storno")
    svc.mark_paid(db, inv.id, "pin", TODAY)
    assert valid(db, c) == 10


def test_app_membership_starts_on_payment_without_second_invoice(db):
    c = member(db)
    inv = svc.sell(db, customer_id=c.id, product_id=product(db).id, today=TODAY, in_app=True)
    svc.mark_paid(db, inv.id, "ideal", TODAY)
    ms = db.query(m.Membership).one()
    assert len(invoices(db)) == 1 and inv.membership_id == ms.id and valid(db, c) == 4
    assert svc.next_billing(ms) == date(2026, 2, 10)


def test_credit_invoice(db):
    start(db, member(db), product(db))
    inv = invoices(db)[0]
    note = svc.credit_invoice(db, inv.id, TODAY)
    assert note.total_cents == -5000 and inv.status == "CREDITED"
    with pytest.raises(RuleError):
        svc.credit_invoice(db, inv.id, TODAY)


# --- boeken

def test_double_booking_and_full_session(db):
    a, b, s = member(db), member(db), lesson(db)
    credit(db, a, 2), credit(db, b)
    svc.book(db, customer_id=a.id, session_id=s.id, now=NOW)
    with pytest.raises(RuleError):
        svc.book(db, customer_id=a.id, session_id=s.id, now=NOW)
    with pytest.raises(SessionFullError):
        svc.book(db, customer_id=b.id, session_id=s.id, now=NOW)
    assert (valid(db, a), valid(db, b)) == (1, 1)


def test_unlimited_uses_no_credits_and_refunds_nothing(db):
    c, s = member(db), lesson(db)
    start(db, c, product(db, club_credits=-1))
    credit(db, c, 1)
    b = svc.book(db, customer_id=c.id, session_id=s.id, now=NOW)
    assert valid(db, c) == 1
    svc.cancel_by_member(db, b.id, NOW)
    assert valid(db, c) == 1


def test_paused_membership_credits_are_unusable_but_pack_works(db):
    c = member(db)
    ms = start(db, c, product(db))
    svc.pause_membership(db, ms.id, None, True, today=TODAY)
    with pytest.raises(RuleError):
        svc.book(db, customer_id=c.id, session_id=lesson(db).id, now=NOW)
    credit(db, c)
    svc.book(db, customer_id=c.id, session_id=lesson(db).id, now=NOW)


def test_waitlist_promotes_first_with_credit(db):
    a, broke, ok, s = member(db), member(db), member(db), lesson(db)
    credit(db, a), credit(db, ok)
    b = svc.book(db, customer_id=a.id, session_id=s.id, now=NOW)
    svc.join_waitlist(db, broke.id, s.id, NOW)
    svc.join_waitlist(db, ok.id, s.id, NOW + timedelta(minutes=1))
    svc.cancel_by_member(db, b.id, NOW)
    booked = db.query(m.Booking).filter_by(status=m.BookingStatus.BOOKED).one()
    assert booked.customer_id == ok.id
    assert [w.customer_id for w in db.query(m.WaitlistEntry)] == [broke.id]


def test_waitlist_only_notifies_within_cancel_deadline(db):
    a, w, s = member(db), member(db), lesson(db)
    credit(db, a), credit(db, w)
    b = svc.book(db, customer_id=a.id, session_id=s.id, now=NOW)
    svc.join_waitlist(db, w.id, s.id, NOW)
    late = s.start_time - timedelta(hours=5)
    with pytest.raises(LateCancellationError):
        svc.cancel_by_member(db, b.id, late)
    svc.cancel_by_staff(db, b.id, True, late)
    assert db.query(m.Booking).filter_by(status=m.BookingStatus.BOOKED).count() == 0
    assert db.query(m.Message).filter_by(kind="waitlist", customer_id=w.id).count() == 1


def test_cancelled_session_refunds_everyone(db):
    a, s = member(db), lesson(db)
    credit(db, a, days=2)
    svc.book(db, customer_id=a.id, session_id=s.id, now=NOW)
    svc.cancel_session(db, s.id, NOW)
    assert valid(db, a, NOW + timedelta(days=13)) == 1


def test_trial_makes_lead_and_only_once(db):
    s = lesson(db, capacity=5)
    kw = dict(name="Kim", email="kim@example.test", phone=None, session_id=s.id, marketing_opt_in=False, now=NOW)
    svc.request_trial(db, **kw)
    assert db.query(m.Customer).one().status == m.CustomerStatus.LEAD
    with pytest.raises(RuleError):
        svc.request_trial(db, **kw)


def test_no_credit_leaves_nothing_behind(db):
    with pytest.raises(InsufficientCreditError):
        svc.book(db, customer_id=member(db).id, session_id=lesson(db).id, now=NOW)
    assert db.query(m.Credit).count() == db.query(m.Booking).count() == 0


# --- rooster, check-in, automatisering

def test_series_keeps_local_time_across_dst_and_generates_once(db):
    s = lesson(db)
    db.add(m.Series(activity_id=s.activity_id, weekday=0, time="19:00", duration_min=60, capacity=5, start_date=date(2026, 3, 16)))
    db.commit()
    svc.generate_series(db, date(2026, 3, 16))
    svc.generate_series(db, date(2026, 3, 16))
    rows = db.query(m.Session).filter(m.Session.series_id.isnot(None)).order_by(m.Session.start_time).all()
    assert len(rows) == 9
    assert {to_local(r.start_time).hour for r in rows} == {19}
    assert {r.start_time.hour for r in rows} == {17, 18}


def test_checkin_rules(db):
    c, s = member(db), lesson(db, start=NOW + timedelta(minutes=30))
    assert not svc.check_in(db, customer_id=c.id, now=NOW).allowed
    credit(db, c)
    b = svc.book(db, customer_id=c.id, session_id=s.id, now=NOW)
    assert svc.check_in(db, customer_id=c.id, now=NOW).allowed
    assert b.status == m.BookingStatus.COMPLETED
    sub = member(db)
    ms = start(db, sub, product(db))
    assert svc.check_in(db, code=svc.ensure_checkin_code(db, sub), now=NOW).allowed
    svc.pause_membership(db, ms.id, None, True, today=TODAY)
    assert not svc.check_in(db, customer_id=sub.id, now=NOW).allowed


def test_reminder_is_sent_once(db):
    c, s = member(db), lesson(db)
    credit(db, c)
    svc.book(db, customer_id=c.id, session_id=s.id, now=NOW)
    for _ in range(2):
        svc.run_automations(db, s.start_time - timedelta(hours=20))
    assert db.query(m.Message).filter_by(kind="reminder").count() == 1


def test_anonymize_keeps_invoices(db):
    c = member(db, email="x@example.test", phone="1", notes="geheim")
    ms = start(db, c, product(db))
    with pytest.raises(RuleError):
        svc.anonymize(db, c.id)
    svc.cancel_membership(db, ms.id, TODAY, today=TODAY)
    svc.run_billing(db, TODAY)
    svc.anonymize(db, c.id)
    assert (c.email, c.phone, c.notes) == (None, None, None) and len(invoices(db)) == 1


# --- Mollie (nagebootst)

@pytest.fixture()
def mollie(monkeypatch):
    monkeypatch.setenv("MOLLIE_API_KEY", "test_x")
    state = {"calls": [], "payment": {}}

    def fake(method, path, body=None, key=None):
        state["calls"].append((method, path, body))
        if method == "GET":
            return state["payment"]
        return {"id": "cst_1"} if path == "/customers" else {
            "id": f"tr_{len(state['calls'])}", "_links": {"checkout": {"href": "https://mollie.test/pay"}}}
    monkeypatch.setattr(integrations, "_mollie", fake)
    return state


def test_first_payment_gives_mandate_then_direct_debit_and_chargeback(db, mollie):
    c = member(db)
    start(db, c, product(db))
    inv = invoices(db)[0]
    assert integrations.create_payment(db, inv) == "https://mollie.test/pay"
    assert mollie["calls"][-1][2]["sequenceType"] == "first"
    mollie["payment"] = {"status": "paid", "method": "ideal", "mandateId": "mdt_1", "metadata": {"invoice_id": inv.id}}
    integrations.handle_webhook(db, inv.mollie_payment_id)
    assert inv.status == "PAID" and c.mollie_mandate_id == "mdt_1"

    svc.run_billing(db, add_months(TODAY, 1))
    assert integrations.collect_due(db) == 1 and integrations.collect_due(db) == 0
    second = invoices(db)[1]
    assert second.status == "PENDING" and mollie["calls"][-1][2]["amount"]["value"] == "50.00"
    mollie["payment"] = {"status": "failed", "metadata": {"invoice_id": second.id}}
    integrations.handle_webhook(db, second.mollie_payment_id)
    assert second.status == "FAILED"

    mollie["payment"] = {"status": "paid", "amountChargedBack": {"value": "50.00"}, "metadata": {"invoice_id": inv.id}}
    integrations.handle_webhook(db, inv.mollie_payment_id)
    assert inv.status == "FAILED"


def test_utc_conversion():
    assert to_utc(datetime(2026, 7, 1, 19)) == datetime(2026, 7, 1, 17)
