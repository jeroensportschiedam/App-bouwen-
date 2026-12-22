"""Regels van het ledenbeheer, bovenop de creditpool-engine (app/engine.py).

LOCK serialiseert alles wat plekken, credits of factuurnummers uitdeelt.
Dat werkt binnen één proces: draai de server dus met één worker.
"""
from __future__ import annotations

import secrets
import threading
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import func

from . import engine as biz
from . import models as m
from .clock import add_months, day_start, euro, fmt, local_date, period_start, to_utc, utcnow
from .errors import InsufficientCreditError, NotFoundError, RuleError, SessionFullError

LOCK = threading.RLock()
BOOKED = m.BookingStatus.BOOKED
GENERATE_DAYS = 56

DEFAULT_SETTINGS = {
    "studio_name": "Mijn studio",
    "address": "",
    "email": "",
    "phone": "",
    "kvk": "",
    "vat_number": "",
    "iban": "",
    "color": "#1f6f5c",
    "payment_days": 14,
    "auto_reminder": True,
    "auto_trial_followup": True,
    "auto_inactive": False,
    "inactive_days": 14,
    "auto_birthday": False,
}


def get(db, model, id_):
    obj = db.get(model, id_) if id_ is not None else None
    if obj is None:
        raise NotFoundError("Dit onderdeel bestaat niet (meer).")
    return obj


def settings(db) -> dict:
    return DEFAULT_SETTINGS | {s.key: s.value for s in db.query(m.Setting) if s.key in DEFAULT_SETTINGS}


def message(db, customer_id: int, kind: str, subject: str, body: str, dedupe: Optional[str] = None) -> bool:
    if dedupe and db.query(m.Message).filter_by(dedupe_key=dedupe).first():
        return False
    db.add(m.Message(customer_id=customer_id, kind=kind, subject=subject, body=body,
                     created_at=utcnow(), dedupe_key=dedupe))
    db.flush()
    return True


# -------------------------------------------------------------------- leden

def ensure_checkin_code(db, customer) -> str:
    if not customer.checkin_code:
        customer.checkin_code = secrets.token_hex(8)
        db.commit()
    return customer.checkin_code


def current_memberships(db, customer_id: int, today: date):
    return [ms for ms in db.query(m.Membership).filter_by(customer_id=customer_id)
            .filter(m.Membership.status != "ENDED") if ms.end_date is None or ms.end_date > today]


def anonymize(db, customer_id: int):
    """AVG-verwijderverzoek: persoonsgegevens weg, facturen blijven voor de bewaarplicht."""
    c = get(db, m.Customer, customer_id)
    if current_memberships(db, c.id, local_date(utcnow())):
        raise RuleError("Beëindig eerst het lopende abonnement.")
    upcoming = biz.list_upcoming_bookings(db, c.id)
    if upcoming:
        raise RuleError("Annuleer eerst de komende boekingen.")
    for user in db.query(m.User).filter_by(customer_id=c.id):
        db.query(m.AuthToken).filter_by(user_id=user.id).delete()
        db.delete(user)
    for model in (m.WorkoutLog, m.Measurement, m.Message, m.WaitlistEntry, m.CheckIn, m.WorkoutPlan):
        db.query(model).filter_by(customer_id=c.id).delete()
    for field in ("email", "phone", "birth_date", "address", "postcode", "city", "emergency_contact", "notes",
                  "tags", "source", "checkin_code", "mollie_customer_id", "mollie_mandate_id"):
        setattr(c, field, None)
    for ms in db.query(m.Membership).filter_by(customer_id=c.id):
        ms.cancel_reason = None
    c.name, c.marketing_opt_in, c.status = f"Verwijderd lid {c.id}", False, m.CustomerStatus.ARCHIVED
    db.commit()


# ------------------------------------------------- facturen en abonnementen

def make_invoice(db, *, customer_id, description, total_cents, vat_rate, today, **extra) -> m.Invoice:
    """Aanroepen binnen LOCK; nummers lopen per jaar door zonder gaten."""
    prefix = f"{today.year}-"
    last = db.query(func.max(m.Invoice.number)).filter(m.Invoice.number.like(prefix + "%")).scalar()
    number = f"{prefix}{int(last.split('-')[1]) + 1 if last else 1:05d}"
    invoice = m.Invoice(number=number, customer_id=customer_id, description=description, total_cents=total_cents,
                        vat_rate=vat_rate, invoice_date=today,
                        due_date=today + timedelta(days=int(settings(db)["payment_days"])), **extra)
    db.add(invoice)
    db.flush()
    return invoice


def _add_credits(db, customer_id, kind, amount, expires: datetime, membership_id=None):
    for _ in range(amount):
        db.add(m.Credit(customer_id=customer_id, session_type=kind, status=m.CreditStatus.VALID,
                        source=m.CreditSource.GRANT, granted_at=utcnow(), expires_at=expires,
                        membership_id=membership_id))


def _grant_pack(db, customer_id, product, today):
    expires = day_start(today + timedelta(days=product.validity_days + 1))
    _add_credits(db, customer_id, m.SessionType.CLUB, max(product.club_credits, 0), expires)
    _add_credits(db, customer_id, m.SessionType.PT, max(product.pt_credits, 0), expires)


def _activate(customer):
    if customer.status != m.CustomerStatus.ACTIVE:
        customer.status = m.CustomerStatus.ACTIVE


def start_membership(db, *, customer_id, product_id, start: date, first_billing: Optional[date] = None,
                     price_cents: Optional[int] = None, today: Optional[date] = None,
                     paid_invoice: Optional[m.Invoice] = None) -> m.Membership:
    today = today or local_date(utcnow())
    with LOCK:
        customer, product = get(db, m.Customer, customer_id), get(db, m.Product, product_id)
        if product.kind != "MEMBERSHIP":
            raise RuleError("Dit product is geen abonnement.")
        first_billing = first_billing or start
        if first_billing < today - timedelta(days=31):
            raise RuleError("De eerste factuurdatum mag niet meer dan een maand terug liggen; "
                            "anders ontstaan er achterstallige facturen.")
        if first_billing < start:
            raise RuleError("De eerste factuurdatum kan niet vóór de startdatum liggen.")
        ms = m.Membership(customer_id=customer.id, product_id=product.id, status="ACTIVE", period_no=0,
                          price_cents=product.price_cents if price_cents is None else price_cents,
                          start_date=start, anchor_date=first_billing)
        db.add(ms)
        db.flush()
        _activate(customer)
        if paid_invoice is not None:
            paid_invoice.membership_id = ms.id
            _bill_period(db, ms, today, invoice=False)
        _bill_due(db, ms, today)
        db.commit()
        return ms


def _bill_period(db, ms, today, invoice=True):
    if ms.next_product_id:
        new = ms.next_product
        if new.interval != ms.product.interval:
            ms.anchor_date, ms.period_no = period_start(ms.anchor_date, ms.product.interval, ms.period_no), 0
        ms.product_id, ms.product, ms.price_cents = new.id, new, new.price_cents
        ms.next_product_id = ms.next_product = None
    product = ms.product
    begin = period_start(ms.anchor_date, product.interval, ms.period_no)
    end = period_start(ms.anchor_date, product.interval, ms.period_no + 1)
    if invoice and ms.price_cents > 0:
        make_invoice(db, customer_id=ms.customer_id, membership_id=ms.id, product_id=product.id, today=today,
                     description=f"{product.name} ({begin:%d-%m-%Y} t/m {end - timedelta(days=1):%d-%m-%Y})",
                     total_cents=ms.price_cents, vat_rate=product.vat_rate)
    until = min(end, ms.end_date) if ms.end_date else end
    if ms.status == "ACTIVE" and until > today:
        _add_credits(db, ms.customer_id, m.SessionType.CLUB, max(product.club_credits, 0), day_start(until), ms.id)
        _add_credits(db, ms.customer_id, m.SessionType.PT, max(product.pt_credits, 0), day_start(until), ms.id)
    ms.period_no += 1


def next_billing(ms) -> Optional[date]:
    if ms.status == "ENDED" or (ms.status == "PAUSED" and ms.pause_billing):
        return None
    due = period_start(ms.anchor_date, ms.product.interval, ms.period_no)
    return None if ms.end_date and due >= ms.end_date else due


def _bill_due(db, ms, today):
    while (due := next_billing(ms)) is not None and due <= today:
        _bill_period(db, ms, today)


def _resume(ms, on: date):
    due = period_start(ms.anchor_date, ms.product.interval, ms.period_no)
    ms.status, ms.paused_until, ms.paused_from = "ACTIVE", None, None
    if ms.pause_billing and due < on:
        ms.anchor_date, ms.period_no = on, 0


def run_billing(db, today: Optional[date] = None) -> int:
    """Verwerkt pauzes, einddatums en vervallen periodes. Veilig om vaker te draaien."""
    today = today or local_date(utcnow())
    with LOCK:
        before = db.query(m.Invoice).count()
        for ms in db.query(m.Membership).filter(m.Membership.status != "ENDED").order_by(m.Membership.id).all():
            if ms.status == "PAUSED" and ms.paused_until and ms.paused_until <= today:
                _resume(ms, ms.paused_until)
            _bill_due(db, ms, today)
            if ms.end_date and ms.end_date <= today:
                ms.status = "ENDED"
                db.flush()
                others = [o for o in current_memberships(db, ms.customer_id, today) if o.id != ms.id]
                if not others and ms.customer.status == m.CustomerStatus.ACTIVE:
                    ms.customer.status = m.CustomerStatus.INACTIVE
            db.commit()
        return db.query(m.Invoice).count() - before


def pause_membership(db, ms_id, until: Optional[date], pause_billing: bool, today=None):
    today = today or local_date(utcnow())
    with LOCK:
        ms = get(db, m.Membership, ms_id)
        if ms.status != "ACTIVE":
            raise RuleError("Alleen een actief abonnement kan worden gepauzeerd.")
        if until and until <= today:
            raise RuleError("Kies een hervattingsdatum in de toekomst.")
        ms.status, ms.paused_from, ms.paused_until, ms.pause_billing = "PAUSED", today, until, pause_billing
        db.commit()
        return ms


def resume_membership(db, ms_id, today=None):
    today = today or local_date(utcnow())
    with LOCK:
        ms = get(db, m.Membership, ms_id)
        if ms.status != "PAUSED":
            raise RuleError("Dit abonnement is niet gepauzeerd.")
        _resume(ms, today)
        _bill_due(db, ms, today)
        db.commit()
        return ms


def cancellation_date(ms, today: date) -> date:
    """Einde minimale looptijd of opzegtermijn, wat het laatst valt."""
    return max(add_months(ms.start_date, ms.product.min_term_months),
               add_months(today, ms.product.notice_months))


def cancel_membership(db, ms_id, end: Optional[date] = None, reason: Optional[str] = None, today=None):
    today = today or local_date(utcnow())
    with LOCK:
        ms = get(db, m.Membership, ms_id)
        if ms.status == "ENDED":
            raise RuleError("Dit abonnement is al beëindigd.")
        if end and end < today:
            raise RuleError("De einddatum ligt in het verleden.")
        ms.end_date = end or cancellation_date(ms, today)
        ms.cancelled_on, ms.cancel_reason = today, reason
        limit = day_start(ms.end_date)
        for credit in db.query(m.Credit).filter_by(membership_id=ms.id, status=m.CreditStatus.VALID):
            credit.expires_at = min(credit.expires_at, limit)
        message(db, ms.customer_id, "membership", "Je opzegging is verwerkt",
                f"Je abonnement {ms.product.name} loopt af op {ms.end_date:%d-%m-%Y}.")
        db.commit()
        return ms


def undo_cancel(db, ms_id):
    with LOCK:
        ms = get(db, m.Membership, ms_id)
        if ms.status == "ENDED" or not ms.end_date:
            raise RuleError("Er is geen lopende opzegging om in te trekken.")
        # Credits van de huidige periode krijgen hun oorspronkelijke einddatum terug.
        period_end = day_start(period_start(ms.anchor_date, ms.product.interval, ms.period_no))
        for credit in db.query(m.Credit).filter_by(membership_id=ms.id, status=m.CreditStatus.VALID,
                                                   source=m.CreditSource.GRANT):
            credit.expires_at = period_end
        ms.end_date = ms.cancelled_on = ms.cancel_reason = None
        db.commit()
        return ms


def change_membership(db, ms_id, product_id):
    with LOCK:
        ms, product = get(db, m.Membership, ms_id), get(db, m.Product, product_id)
        if ms.status == "ENDED" or product.kind != "MEMBERSHIP":
            raise RuleError("Deze wijziging is niet mogelijk.")
        ms.next_product_id = None if product.id == ms.product_id else product.id
        db.commit()
        return ms


def sell(db, *, customer_id, product_id, today=None, in_app=False) -> m.Invoice:
    """Verkoop aan de balie levert direct; een aankoop in de app pas na betaling."""
    today = today or local_date(utcnow())
    with LOCK:
        customer, product = get(db, m.Customer, customer_id), get(db, m.Product, product_id)
        if in_app:
            if not (product.active and product.in_shop):
                raise RuleError("Dit product is niet te koop in de app.")
            if db.query(m.Invoice).filter_by(customer_id=customer_id, product_id=product_id, deliver_on_paid=True) \
                    .filter(m.Invoice.status.in_(["OPEN", "PENDING", "FAILED"])).first():
                raise RuleError("Je hebt voor dit product al een openstaande bestelling. Betaal die eerst.")
        elif product.kind != "PACK":
            raise RuleError("Start een abonnement via 'Abonnement toevoegen'.")
        invoice = make_invoice(db, customer_id=customer.id, product_id=product.id, description=product.name,
                               total_cents=product.price_cents, vat_rate=product.vat_rate, today=today,
                               deliver_on_paid=in_app)
        if not in_app:
            _grant_pack(db, customer.id, product, today)
            _activate(customer)
        if invoice.total_cents == 0:
            _paid(db, invoice, "gratis", today)
        db.commit()
        return invoice


def _paid(db, invoice, method, today):
    if invoice.status in ("PAID", "CREDITED"):
        return
    invoice.status, invoice.method, invoice.paid_at, invoice.error = "PAID", method, utcnow(), None
    if invoice.deliver_on_paid:
        invoice.deliver_on_paid = False
        _activate(invoice.customer)
        if invoice.product.kind == "PACK":
            _grant_pack(db, invoice.customer_id, invoice.product, today)
        else:
            start_membership(db, customer_id=invoice.customer_id, product_id=invoice.product_id, start=today,
                             today=today, paid_invoice=invoice)


def mark_paid(db, invoice_id, method, today=None):
    with LOCK:
        invoice = get(db, m.Invoice, invoice_id)
        if invoice.status in ("PAID", "CREDITED") or invoice.credit_for_id:
            raise RuleError("Deze factuur is al afgehandeld.")
        _paid(db, invoice, method, today or local_date(utcnow()))
        db.commit()
        return invoice


def mark_failed(db, invoice_id, error):
    with LOCK:
        invoice = get(db, m.Invoice, invoice_id)
        if invoice.status == "CREDITED" or invoice.credit_for_id:
            raise RuleError("Deze factuur is al gecrediteerd.")
        invoice.status, invoice.error, invoice.paid_at = "FAILED", error, None
        message(db, invoice.customer_id, "payment", "Je betaling is niet gelukt",
                f"De betaling van factuur {invoice.number} ({euro(invoice.total_cents)}) is niet gelukt. "
                "Open de app om alsnog te betalen of neem contact met ons op.",
                dedupe=f"failed-{invoice.id}-{invoice.attempts}")
        db.commit()
        return invoice


def credit_invoice(db, invoice_id, today=None):
    today = today or local_date(utcnow())
    with LOCK:
        inv = get(db, m.Invoice, invoice_id)
        if inv.status == "CREDITED" or inv.credit_for_id:
            raise RuleError("Deze factuur is al gecrediteerd.")
        if inv.status == "PENDING":
            raise RuleError("Er loopt nog een betaling. Wacht tot die is verwerkt.")
        credit = make_invoice(db, customer_id=inv.customer_id, description=f"Creditfactuur bij {inv.number}",
                              total_cents=-inv.total_cents, vat_rate=inv.vat_rate, today=today, credit_for_id=inv.id)
        credit.status = inv.status = "CREDITED"
        inv.deliver_on_paid = False
        db.commit()
        return credit


# ------------------------------------------------------------------- rooster

def create_session(db, *, activity_id, start: datetime, duration_min=None, capacity=None, trainer_id=None,
                   location_id=None, series_id=None, note=None):
    a = get(db, m.Activity, activity_id)
    is_pt = a.session_type == m.SessionType.PT
    if is_pt and not trainer_id:
        raise RuleError("Kies een trainer voor een PT-tijdslot.")
    s = m.Session(session_type=a.session_type, activity_id=a.id, start_time=start,
                  end_time=start + timedelta(minutes=duration_min or a.duration_min),
                  capacity=capacity or a.capacity, trainer_id=trainer_id, location_id=location_id, is_open=True,
                  series_id=series_id, min_participants=a.min_participants, waitlist_enabled=True, note=note)
    db.add(s)
    db.flush()
    return s


def generate_series(db, today=None):
    today = today or local_date(utcnow())
    with LOCK:
        for sr in db.query(m.Series).all():
            horizon = today + timedelta(days=GENERATE_DAYS)
            if sr.end_date:
                horizon = min(horizon, sr.end_date)
            day = max(sr.start_date, sr.generated_until + timedelta(days=1) if sr.generated_until else today, today)
            while day <= horizon:
                if day.weekday() == sr.weekday:
                    start = to_utc(datetime.combine(day, datetime.strptime(sr.time, "%H:%M").time()))
                    create_session(db, activity_id=sr.activity_id, start=start, duration_min=sr.duration_min,
                                   capacity=sr.capacity, trainer_id=sr.trainer_id, location_id=sr.location_id,
                                   series_id=sr.id)
                day += timedelta(days=1)
            sr.generated_until = max(horizon, sr.generated_until or horizon)
        db.commit()


def end_series(db, series_id, last_day: date):
    """Stopt de reeks; lessen na last_day worden geannuleerd met teruggave van credits."""
    with LOCK:
        sr = get(db, m.Series, series_id)
        sr.end_date = last_day
        db.commit()
        for s in db.query(m.Session).filter(m.Session.series_id == sr.id, m.Session.cancelled_at.is_(None),
                                            m.Session.start_time >= max(day_start(last_day + timedelta(days=1)),
                                                                        utcnow())).all():
            cancel_session(db, s.id)


def booked_counts(db, session_ids) -> dict:
    """Bezetting: geboekt, aanwezig of no-show telt als ingenomen plek."""
    rows = db.query(m.Booking.session_id, func.count()).filter(
        m.Booking.session_id.in_(list(session_ids)),
        m.Booking.status.in_([BOOKED, m.BookingStatus.COMPLETED, m.BookingStatus.NO_SHOW]),
    ).group_by(m.Booking.session_id).all()
    return dict(rows)


def session_name(s) -> str:
    return s.activity.name if s.activity else ("Personal training" if s.session_type == m.SessionType.PT else "Clubtraining")


def _pick_credit(db, customer_id, session, now, today):
    """Onbeperkt abonnement gaat voor; anders het eerst vervallende credit.
    Credits van een gepauzeerd abonnement tellen niet mee."""
    memberships = current_memberships(db, customer_id, today)
    day = local_date(session.start_time)
    for ms in memberships:
        allowance = ms.product.club_credits if session.session_type == m.SessionType.CLUB else ms.product.pt_credits
        if (allowance == m.UNLIMITED and ms.status == "ACTIVE" and ms.start_date <= day
                and (ms.end_date is None or day < ms.end_date)):
            credit = m.Credit(customer_id=customer_id, session_type=session.session_type, granted_at=now,
                              status=m.CreditStatus.VALID, source=m.CreditSource.GRANT, membership_id=ms.id,
                              expires_at=max(session.end_time, now + timedelta(minutes=1)), unlimited=True)
            db.add(credit)
            db.flush()
            return credit.id
    paused = {ms.id for ms in memberships if ms.status == "PAUSED"}
    valid = biz.get_valid_credits(db, customer_id, session_type=session.session_type, now=now)
    usable = [c for c in valid if c.membership_id not in paused]
    if usable:
        return min(usable, key=lambda c: c.expires_at).id
    if paused:
        raise RuleError("Je abonnement is gepauzeerd. Hervat het om weer te kunnen boeken.")
    kind = "clubtraining" if session.session_type == m.SessionType.CLUB else "personal training"
    raise InsufficientCreditError(f"Er is geen geldig credit voor {kind}. Koop een rittenkaart of abonnement in de shop.")


def book(db, *, customer_id, session_id, now=None, by_staff=False, notify=True) -> m.Booking:
    now = now or utcnow()
    with LOCK:
        customer, s = get(db, m.Customer, customer_id), get(db, m.Session, session_id)
        if customer.status == m.CustomerStatus.ARCHIVED:
            raise RuleError("Dit lid is gearchiveerd.")
        if s.cancelled_at:
            raise RuleError("Deze les is geannuleerd.")
        if (s.end_time if by_staff else s.start_time) <= now:
            raise RuleError("Deze les is al begonnen.")
        if db.query(m.Booking).filter(m.Booking.session_id == s.id, m.Booking.customer_id == customer_id,
                                      m.Booking.status.in_([BOOKED, m.BookingStatus.COMPLETED])).first():
            raise RuleError("Er is al een boeking voor deze les.")
        if booked_counts(db, [s.id]).get(s.id, 0) >= s.capacity:
            raise SessionFullError("Deze les zit vol.")
        try:
            credit_id = _pick_credit(db, customer_id, s, now, local_date(now))
            booking = biz.book_session(db, customer_id=customer_id, session_id=s.id, credit_id=credit_id, now=now)
        except Exception:
            db.rollback()
            raise
        db.query(m.WaitlistEntry).filter_by(session_id=s.id, customer_id=customer_id).delete()
        if notify:
            message(db, customer_id, "booking", f"Je bent ingeschreven: {session_name(s)}",
                    f"Je plek voor {session_name(s)} op {fmt(s.start_time)} is bevestigd.")
        db.commit()
        return booking


def deadline_hours(s) -> int:
    return biz.CLUB_CANCEL_DEADLINE_HOURS if s.session_type == m.SessionType.CLUB else biz.PT_CANCEL_DEADLINE_HOURS


def cancel_by_member(db, booking_id, now=None):
    now = now or utcnow()
    with LOCK:
        booking = biz.cancel_booking(db, booking_id=booking_id, cancel_time=now)
        original = db.get(m.Credit, booking.credit_id)
        refund = db.query(m.Credit).filter_by(refunded_from_booking_id=booking.id).one()
        refund.membership_id = original.membership_id
        if original.unlimited:  # onbeperkt abonnement: er valt niets terug te geven
            refund.status = m.CreditStatus.EXPIRED
        db.commit()
        promote_waitlist(db, booking.session_id, now)
        return booking


def _studio_refund(db, booking, now):
    """Teruggave op initiatief van de studio: oude geldigheid, met minimaal 14 dagen."""
    original = db.get(m.Credit, booking.credit_id)
    booking.status, booking.cancelled_at = m.BookingStatus.CANCELLED_ON_TIME, now
    if not original.unlimited:
        db.add(m.Credit(customer_id=booking.customer_id, session_type=original.session_type,
                        status=m.CreditStatus.VALID, source=m.CreditSource.REFUND, granted_at=now,
                        expires_at=max(original.expires_at, now + timedelta(days=14)),
                        refunded_from_booking_id=booking.id, membership_id=original.membership_id))


def cancel_by_staff(db, booking_id, refund: bool, now=None):
    now = now or utcnow()
    with LOCK:
        b = get(db, m.Booking, booking_id)
        if b.status not in (BOOKED, m.BookingStatus.NO_SHOW):
            raise RuleError("Deze boeking is al afgehandeld.")
        if refund:
            _studio_refund(db, b, now)
        else:
            b.status, b.cancelled_at = m.BookingStatus.CANCELLED_NO_REFUND, now
        message(db, b.customer_id, "booking", f"Je bent uitgeschreven: {session_name(b.session)}",
                f"Je boeking voor {session_name(b.session)} op {fmt(b.session.start_time)} is geannuleerd"
                + (" en je credit is teruggegeven." if refund else "."))
        db.commit()
        promote_waitlist(db, b.session_id, now)
        return b


def cancel_session(db, session_id, now=None):
    now = now or utcnow()
    with LOCK:
        s = get(db, m.Session, session_id)
        if s.cancelled_at:
            raise RuleError("Deze les is al geannuleerd.")
        s.cancelled_at, s.is_open = now, False
        for b in db.query(m.Booking).filter_by(session_id=s.id, status=BOOKED).all():
            _studio_refund(db, b, now)
            message(db, b.customer_id, "booking", f"Les geannuleerd: {session_name(s)}",
                    f"Helaas gaat {session_name(s)} op {fmt(s.start_time)} niet door. Je credit is niet verbruikt.")
        db.query(m.WaitlistEntry).filter_by(session_id=s.id).delete()
        db.commit()
        return s


def join_waitlist(db, customer_id, session_id, now=None):
    now = now or utcnow()
    with LOCK:
        s = get(db, m.Session, session_id)
        if s.cancelled_at or not s.is_open or s.start_time <= now or s.waitlist_enabled is False:
            raise RuleError("Voor deze les is geen wachtlijst.")
        if db.query(m.Booking).filter_by(session_id=s.id, customer_id=customer_id, status=BOOKED).first():
            raise RuleError("Je bent al ingeschreven voor deze les.")
        if booked_counts(db, [s.id]).get(s.id, 0) < s.capacity:
            raise RuleError("Er is nog plek: je kunt direct boeken.")
        if not db.query(m.WaitlistEntry).filter_by(session_id=s.id, customer_id=customer_id).first():
            db.add(m.WaitlistEntry(session_id=s.id, customer_id=customer_id, created_at=now))
            db.commit()


def promote_waitlist(db, session_id, now=None):
    """Vult vrije plekken op volgorde van aanmelding. Binnen de afmeldtermijn wordt niemand
    automatisch ingeschreven (afmelden kan dan niet meer), maar krijgt iedereen bericht."""
    now = now or utcnow()
    with LOCK:
        s = get(db, m.Session, session_id)
        if s.cancelled_at or not s.is_open or s.start_time <= now:
            return
        entries = db.query(m.WaitlistEntry).filter_by(session_id=s.id) \
            .order_by(m.WaitlistEntry.created_at, m.WaitlistEntry.id).all()
        free = s.capacity - booked_counts(db, [s.id]).get(s.id, 0)
        if free <= 0 or not entries:
            return
        if s.start_time - now < timedelta(hours=deadline_hours(s)):
            for e in entries:
                message(db, e.customer_id, "waitlist", f"Plek vrij: {session_name(s)}",
                        f"Er is een plek vrij voor {session_name(s)} op {fmt(s.start_time)}. "
                        "Wie het eerst boekt, heeft de plek. Afmelden kan niet meer.")
            db.commit()
            return
        for customer_id in [e.customer_id for e in entries]:
            if free <= 0:
                break
            try:
                book(db, customer_id=customer_id, session_id=session_id, now=now, notify=False)
            except (RuleError, InsufficientCreditError):
                continue  # geen geldig credit: volgende op de lijst
            message(db, customer_id, "waitlist", f"Je hebt een plek: {session_name(s)}",
                    f"Er kwam een plek vrij. Je bent nu ingeschreven voor {session_name(s)} op {fmt(s.start_time)}.")
            db.commit()
            free -= 1


def set_attendance(db, booking_id, status: str, now=None):
    with LOCK:
        b = get(db, m.Booking, booking_id)
        allowed = (BOOKED, m.BookingStatus.COMPLETED, m.BookingStatus.NO_SHOW)
        if b.status not in allowed or m.BookingStatus(status) not in allowed:
            raise RuleError("Deze boeking is geannuleerd.")
        if status == "NO_SHOW" and b.session.start_time > (now or utcnow()):
            raise RuleError("De les is nog niet begonnen.")
        b.status = m.BookingStatus(status)
        db.commit()
        return b


def request_trial(db, *, name, email, phone, session_id, marketing_opt_in, now=None):
    """Proefles via de website: maakt een lead met één credit en boekt de les."""
    now = now or utcnow()
    with LOCK:
        s = get(db, m.Session, session_id)
        if not (s.activity and s.activity.trial_allowed and s.is_open) or s.start_time <= now:
            raise RuleError("Voor deze les kun je geen proefles boeken.")
        if db.query(m.Customer).filter(func.lower(m.Customer.email) == email.lower()).first():
            raise RuleError("Met dit e-mailadres kunnen we geen proefles boeken. Log in of neem contact op.")
        if booked_counts(db, [s.id]).get(s.id, 0) >= s.capacity:
            raise SessionFullError("Deze les zit vol. Kies een ander moment.")
        c = m.Customer(name=name, email=email, phone=phone, membership_type=s.session_type,
                       status=m.CustomerStatus.LEAD, customer_since=local_date(now), source="Proefles website",
                       marketing_opt_in=marketing_opt_in)
        db.add(c)
        db.flush()
        _add_credits(db, c.id, s.session_type, 1, s.end_time)
        db.flush()
        return book(db, customer_id=c.id, session_id=s.id, now=now)


# ------------------------------------------------------------------- toegang

def check_in(db, *, code=None, customer_id=None, now=None) -> m.CheckIn:
    now = now or utcnow()
    with LOCK:
        if customer_id:
            c = get(db, m.Customer, customer_id)
        else:
            c = db.query(m.Customer).filter_by(checkin_code=(code or "").strip()).first() if (code or "").strip() else None
            if c is None:
                raise NotFoundError("Onbekende code.")
        booking = (db.query(m.Booking).join(m.Session).filter(
            m.Booking.customer_id == c.id, m.Booking.status.in_([BOOKED, m.BookingStatus.COMPLETED]),
            m.Session.start_time <= now + timedelta(hours=1), m.Session.end_time >= now)
            .order_by(m.Session.start_time).first())
        today = local_date(now)
        memberships = [x for x in current_memberships(db, c.id, today) if x.start_date <= today]
        if c.status == m.CustomerStatus.ARCHIVED:
            allowed, reason = False, "Lid is gearchiveerd"
        elif booking:
            allowed, reason = True, f"Aanwezig bij {session_name(booking.session)}"
            booking.status = m.BookingStatus.COMPLETED
        elif any(x.status == "ACTIVE" for x in memberships):
            allowed, reason = True, "Actief abonnement"
        elif memberships:
            allowed, reason = False, "Abonnement is gepauzeerd"
        else:
            allowed, reason = False, "Geen actief abonnement of boeking"
        entry = m.CheckIn(customer_id=c.id, at=now, allowed=allowed, reason=reason)
        db.add(entry)
        db.commit()
        return entry


# ------------------------------------------------------- rapportage en taken

def last_visits(db) -> dict:
    seen = dict(db.query(m.CheckIn.customer_id, func.max(m.CheckIn.at)).filter(m.CheckIn.allowed.is_(True))
                .group_by(m.CheckIn.customer_id).all())
    for cid, at in db.query(m.Booking.customer_id, func.max(m.Session.start_time)).join(m.Session) \
            .filter(m.Booking.status == m.BookingStatus.COMPLETED).group_by(m.Booking.customer_id):
        seen[cid] = max(at, seen.get(cid, at))
    return seen


def at_risk(db, now=None) -> list[dict]:
    """Leden met een actief abonnement die langer dan de ingestelde termijn niet trainden."""
    now = now or utcnow()
    limit = now - timedelta(days=int(settings(db)["inactive_days"]))
    seen, out, done = last_visits(db), [], set()
    for ms in db.query(m.Membership).filter_by(status="ACTIVE"):
        last = seen.get(ms.customer_id)
        if ms.customer_id not in done and (last or day_start(ms.start_date)) < limit:
            done.add(ms.customer_id)
            out.append({"id": ms.customer_id, "name": ms.customer.name, "last_visit": last})
    return sorted(out, key=lambda r: r["last_visit"] or datetime.min)


def reports(db, now=None) -> dict:
    now = now or utcnow()
    today = local_date(now)
    month = today.replace(day=1)
    running = [x for x in db.query(m.Membership).filter(m.Membership.status != "ENDED") if x.start_date <= today]
    billed = [x for x in running if not (x.status == "PAUSED" and x.pause_billing)]
    mrr = sum(x.price_cents * (13 / 12 if x.product.interval == "FOUR_WEEKS" else 1) for x in billed)

    months = [add_months(month, -i) for i in range(11, -1, -1)]
    revenue = {d: 0 for d in months}
    for inv in db.query(m.Invoice).filter(m.Invoice.status == "PAID", m.Invoice.paid_at >= day_start(months[0])):
        key = local_date(inv.paid_at).replace(day=1)
        if key in revenue:
            revenue[key] += inv.total_cents

    since = now - timedelta(days=30)
    past = db.query(m.Session).filter(m.Session.start_time.between(since, now), m.Session.cancelled_at.is_(None)).all()
    counts = booked_counts(db, [s.id for s in past])
    per = defaultdict(lambda: [0, 0, 0])
    for s in past:
        row = per[session_name(s)]
        row[0] += 1
        row[1] += counts.get(s.id, 0)
        row[2] += s.capacity
    att = dict(db.query(m.Booking.status, func.count()).join(m.Session)
               .filter(m.Session.start_time.between(since, now)).group_by(m.Booking.status).all())
    present, missed = att.get(m.BookingStatus.COMPLETED, 0), att.get(m.BookingStatus.NO_SHOW, 0)

    trials = db.query(m.Customer).filter_by(source="Proefles website").all()
    customers_with_ms = {x for (x,) in db.query(m.Membership.customer_id).distinct()}
    unpaid = db.query(m.Invoice).filter(m.Invoice.status.in_(["OPEN", "PENDING", "FAILED"])).all()
    return {
        "active_members": len({x.customer_id for x in running}),
        "paused": len({x.customer_id for x in running if x.status == "PAUSED"}),
        "new_memberships": db.query(m.Membership).filter(m.Membership.start_date.between(month, today)).count(),
        "cancellations": db.query(m.Membership).filter(m.Membership.cancelled_on.between(month, today)).count(),
        "mrr_cents": round(mrr),
        "unpaid_cents": sum(i.total_cents for i in unpaid),
        "failed_count": sum(i.status == "FAILED" for i in unpaid),
        "revenue": [{"month": d, "cents": revenue[d]} for d in months],
        "activities": [{"name": k, "sessions": v[0], "booked": v[1], "capacity": v[2]} for k, v in sorted(per.items())],
        "present": present, "no_show": missed,
        "checkins_30d": db.query(m.CheckIn).filter(m.CheckIn.at >= since, m.CheckIn.allowed.is_(True)).count(),
        "trials": len(trials), "trials_converted": sum(c.id in customers_with_ms for c in trials),
        "at_risk": at_risk(db, now),
    }


def run_automations(db, now=None):
    now = now or utcnow()
    conf, today = settings(db), local_date(now)
    with LOCK:
        if conf["auto_reminder"]:
            for b in db.query(m.Booking).join(m.Session).filter(
                    m.Booking.status == BOOKED, m.Session.start_time.between(now, now + timedelta(hours=24))):
                if b.session.start_time - b.booked_at < timedelta(hours=24):
                    continue  # net pas geboekt
                message(db, b.customer_id, "reminder", f"Herinnering: {session_name(b.session)}",
                        f"Tot {fmt(b.session.start_time)} bij {session_name(b.session)}!", f"remind-{b.id}")
        if conf["auto_trial_followup"]:
            for b in db.query(m.Booking).join(m.Session).join(m.Customer, m.Customer.id == m.Booking.customer_id).filter(
                    m.Customer.status == m.CustomerStatus.LEAD, m.Booking.status == m.BookingStatus.COMPLETED,
                    m.Session.end_time.between(now - timedelta(days=7), now - timedelta(hours=12))):
                message(db, b.customer_id, "trial", "Hoe was je proefles?",
                        f"Leuk dat je bij {conf['studio_name']} hebt getraind! Wil je verder? Reageer op dit "
                        "bericht, dan helpen we je aan een passend abonnement.", f"trial-{b.customer_id}")
        if conf["auto_inactive"]:
            for r in at_risk(db, now):
                stamp = r["last_visit"].date() if r["last_visit"] else "nooit"
                message(db, r["id"], "inactive", "We missen je!",
                        "Je hebt al even niet getraind. Zullen we samen je volgende training plannen?",
                        f"inactive-{r['id']}-{stamp}")
        if conf["auto_birthday"]:
            for c in db.query(m.Customer).filter(m.Customer.status == m.CustomerStatus.ACTIVE,
                                                 m.Customer.birth_date.isnot(None)):
                if (c.birth_date.month, c.birth_date.day) == (today.month, today.day):
                    message(db, c.id, "birthday", "Gefeliciteerd!",
                            f"Namens iedereen bij {conf['studio_name']}: een fijne verjaardag!",
                            f"birthday-{c.id}-{today.year}")
        db.commit()
