"""Ledenbeheersysteem: webserver en API. Start met: uvicorn app.server:app

Regels staan in services.py; hier alleen invoer, rechten en weergave.
/api/admin = medewerkers, /api/my = leden, /api/public = zonder login.
"""
import asyncio
import csv
import enum
import html
import io
import logging
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Literal, Optional

import segno
from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, or_

from . import auth, integrations
from . import models as m
from . import services as svc
from .clock import day_start, euro, local_date, to_utc, utcnow
from .database import SessionLocal, get_db, init_db
from .errors import CreditPoolError, LateCancellationError, NotFoundError
from .engine import get_cancellation_window, get_valid_credits

log = logging.getLogger("ledenbeheer")
STATIC = Path(__file__).resolve().parent.parent / "static" / "leden"


def run_jobs():
    db = SessionLocal()
    try:
        for job in (svc.run_billing, svc.generate_series, integrations.collect_due, svc.run_automations,
                    integrations.deliver_messages):
            try:
                job(db)
            except Exception:  # één mislukte taak mag de andere niet tegenhouden
                db.rollback()
                log.exception("Achtergrondtaak %s mislukt", job.__name__)
    finally:
        db.close()


async def _job_loop():
    while True:
        await asyncio.to_thread(run_jobs)
        await asyncio.sleep(300)


@asynccontextmanager
async def lifespan(_app):
    init_db()
    task = asyncio.create_task(_job_loop())
    yield
    task.cancel()


app = FastAPI(title="Ledenbeheer", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(CreditPoolError)
def on_rule_error(_request, exc):
    return JSONResponse({"detail": str(exc)}, 404 if isinstance(exc, NotFoundError) else 409)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    embed = request.url.path == "/widget"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors " + ("*" if embed else "'none'"))
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api"):
        response.headers["Cache-Control"] = "no-store"
    return response


# ------------------------------------------------------------------ hulpjes

def val(v):
    if isinstance(v, datetime):
        return v.isoformat(timespec="seconds") + "Z"
    if isinstance(v, date):
        return v.isoformat()
    return v.value if isinstance(v, enum.Enum) else v


def ser(obj, *fields, **extra) -> dict:
    fields = fields or [c.name for c in obj.__table__.columns]
    return {f: val(getattr(obj, f)) for f in fields} | {k: val(v) for k, v in extra.items()}


class In(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


Name = Field(min_length=1, max_length=200)


def valid_email(v):
    if not v:
        return None
    v = v.lower()
    if v.count("@") != 1 or "." not in v.split("@")[1] or any(c.isspace() for c in v) or len(v) > 254:
        raise ValueError("ongeldig e-mailadres")
    return v


def apply(obj, data: BaseModel):
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(obj, k, v)


def invoice_out(i):
    overdue = i.status == "OPEN" and i.due_date < local_date(utcnow())
    return ser(i, customer_name=i.customer.name, overdue=overdue)


def membership_out(ms):
    return ser(ms, "id", "customer_id", "product_id", "status", "price_cents", "start_date", "end_date",
               "paused_until", "pause_billing", "cancelled_on", "cancel_reason",
               product=ms.product.name, interval=ms.product.interval, club_credits=ms.product.club_credits,
               pt_credits=ms.product.pt_credits, next_product=ms.next_product.name if ms.next_product else None,
               next_billing=svc.next_billing(ms),
               earliest_end=svc.cancellation_date(ms, local_date(utcnow())))


def session_out(s, booked, waiting=0):
    a = s.activity
    return ser(s, "id", "start_time", "end_time", "capacity", "session_type", "note", "trainer_id", "location_id",
               "series_id", "min_participants", "activity_id", name=svc.session_name(s),
               color=a.color if a else "#1f6f5c", description=a.description if a else None,
               trainer=s.trainer.name if s.trainer else None, location=s.location.name if s.location else None,
               cancelled=bool(s.cancelled_at), booked=booked, waiting=waiting)


def sessions_between(db, start: date, end: date):
    if (end - start).days > 62:
        raise HTTPException(422, "Kies een kortere periode.")
    rows = db.query(m.Session).filter(m.Session.start_time >= day_start(start),
                                      m.Session.start_time < day_start(end + timedelta(days=1))) \
        .order_by(m.Session.start_time).all()
    ids = [s.id for s in rows]
    waiting = dict(db.query(m.WaitlistEntry.session_id, func.count()).filter(m.WaitlistEntry.session_id.in_(ids))
                   .group_by(m.WaitlistEntry.session_id).all())
    return rows, svc.booked_counts(db, ids), waiting


def booking_out(b):
    return ser(b, "id", "status", "booked_at", "customer_id", "session_id", customer=b.customer.name,
               name=svc.session_name(b.session), start_time=b.session.start_time)


def training_data(db, customer_id):
    plans = db.query(m.WorkoutPlan).filter_by(customer_id=customer_id).order_by(m.WorkoutPlan.id.desc())
    logs = db.query(m.WorkoutLog).filter_by(customer_id=customer_id) \
        .order_by(m.WorkoutLog.date.desc(), m.WorkoutLog.id.desc()).limit(200)
    meas = db.query(m.Measurement).filter_by(customer_id=customer_id).order_by(m.Measurement.date)
    return {"plans": [ser(p) for p in plans],
            "logs": [ser(x, plan=x.plan.name if x.plan else None) for x in logs],
            "measurements": [ser(x) for x in meas],
            "exercises": [ser(e) for e in db.query(m.Exercise).order_by(m.Exercise.name)]}


# ---------------------------------------------------------------- inloggen

public = APIRouter(prefix="/api/public")


class LoginIn(In):
    email: str
    password: str = Field(max_length=200)


class PasswordIn(In):
    token: str
    password: str = Field(min_length=10, max_length=200)


class ForgotIn(In):
    email: str


def set_login(db, user, request, response):
    token = auth.new_token(db, user, "LOGIN", timedelta(days=auth.LOGIN_DAYS))
    secure = request.url.scheme == "https" or integrations.public_url().startswith("https://")
    response.set_cookie(auth.COOKIE, token, max_age=auth.LOGIN_DAYS * 86400, httponly=True, samesite="lax",
                        secure=secure)
    return {"role": user.role}


@public.post("/login")
def login(data: LoginIn, request: Request, response: Response, db=Depends(get_db)):
    key = f"login:{data.email.lower()}"
    auth.throttle(key, 8, 600)
    user = db.query(m.User).filter_by(email=data.email.lower()).first()
    if not auth.verify_password(data.password, user.password_hash if user else None) or not user.active:
        raise HTTPException(401, "E-mailadres of wachtwoord klopt niet.")
    auth.clear_throttle(key)
    return set_login(db, user, request, response)


@public.post("/logout")
def logout(request: Request, response: Response, db=Depends(get_db)):
    row = auth.find_token(db, request.cookies.get(auth.COOKIE), "LOGIN")
    if row:
        db.delete(row)
        db.commit()
    response.delete_cookie(auth.COOKIE)
    return {}


@public.post("/set-password")
def set_password(data: PasswordIn, request: Request, response: Response, db=Depends(get_db)):
    row = auth.find_token(db, data.token, "PASSWORD")
    if not row:
        raise HTTPException(400, "Deze link is verlopen of al gebruikt. Vraag een nieuwe aan.")
    user = row.user
    user.password_hash = auth.hash_password(data.password)
    db.query(m.AuthToken).filter_by(user_id=user.id).delete()
    db.commit()
    return set_login(db, user, request, response)


def password_link(db, user, days=7):
    return f"{integrations.public_url()}/login#token=" + auth.new_token(db, user, "PASSWORD", timedelta(days=days))


def mail_link(db, user, subject, intro, days=7) -> tuple[str, bool]:
    """De link komt niet in de berichtenlijst: wie hem ziet, kan het account overnemen."""
    link, sent = password_link(db, user, days), False
    if integrations.smtp_enabled():
        try:
            integrations.send_mail(user.email, subject, f"{intro}\n\n{link}\n")
            sent = True
        except Exception:
            log.exception("Wachtwoordmail niet verzonden")
    return link, sent


@public.post("/forgot")
def forgot(data: ForgotIn, db=Depends(get_db)):
    auth.throttle(f"forgot:{data.email.lower()}", 3, 3600)
    user = db.query(m.User).filter_by(email=data.email.lower(), active=True).first()
    if user and integrations.smtp_enabled():
        mail_link(db, user, "Nieuw wachtwoord instellen", "Stel via deze link een nieuw wachtwoord in:", 1)
    return {}


@public.get("/info")
def info(user=Depends(auth.optional_user), db=Depends(get_db)):
    conf = svc.settings(db)
    me = {"role": user.role, "email": user.email,
          "name": user.customer.name if user.customer else user.trainer.name if user.trainer else user.email
          } if user else None
    return {"studio": {k: conf[k] for k in ("studio_name", "color", "email", "phone", "address", "iban")}, "me": me,
            "mollie": integrations.mollie_enabled(), "smtp": integrations.smtp_enabled(),
            "url": integrations.public_url()}


@public.get("/sessions")
def public_sessions(start: Optional[date] = None, db=Depends(get_db)):
    start = max(start or local_date(utcnow()), local_date(utcnow()))
    rows, booked, _ = sessions_between(db, start, start + timedelta(days=6))
    return [ser(s, "id", "start_time", "end_time", name=svc.session_name(s), color=s.activity.color,
                description=s.activity.description, trainer=s.trainer.name if s.trainer else None,
                free=max(s.capacity - booked.get(s.id, 0), 0), trial=s.activity.trial_allowed)
            for s in rows if s.activity and s.is_open and s.start_time > utcnow()]


class TrialIn(In):
    session_id: int
    name: str = Name
    email: str
    phone: Optional[str] = Field(None, max_length=30)
    marketing_opt_in: bool = False
    _email = field_validator("email")(valid_email)


@public.post("/trial")
def trial(data: TrialIn, request: Request, db=Depends(get_db)):
    auth.throttle(f"trial:{request.client.host if request.client else ''}", 10, 3600)
    if not data.email:
        raise HTTPException(422, "Vul je e-mailadres in.")
    svc.request_trial(db, **data.model_dump())
    return {}


@public.post("/mollie-webhook")
def mollie_webhook(id: str = Form(max_length=100), db=Depends(get_db)):
    if not integrations.mollie_enabled() or not id.replace("_", "").isalnum():
        raise HTTPException(404)
    integrations.handle_webhook(db, id)
    return {}


# -------------------------------------------------------------- medewerkers

admin = APIRouter(prefix="/api/admin", dependencies=[Depends(auth.staff)])
OWNER = [Depends(auth.owner)]


class MemberIn(In):
    name: str = Name
    email: Optional[str] = None
    phone: Optional[str] = None
    birth_date: Optional[date] = None
    address: Optional[str] = None
    postcode: Optional[str] = None
    city: Optional[str] = None
    emergency_contact: Optional[str] = None
    notes: Optional[str] = None
    tags: Optional[str] = None
    source: Optional[str] = None
    customer_since: Optional[date] = None
    marketing_opt_in: bool = False
    status: m.CustomerStatus = m.CustomerStatus.ACTIVE
    _email = field_validator("email")(valid_email)


class MemberPatch(MemberIn):
    name: str = Field(None, min_length=1, max_length=200)


def check_email(db, email, customer_id=None):
    if email and (db.query(m.Customer).filter(func.lower(m.Customer.email) == email, m.Customer.id != customer_id).first()
                  if customer_id else db.query(m.Customer).filter(func.lower(m.Customer.email) == email).first()):
        raise HTTPException(409, "Er bestaat al een lid met dit e-mailadres.")


@admin.get("/members")
def members(q: str = "", status: Optional[m.CustomerStatus] = None, db=Depends(get_db)):
    query = db.query(m.Customer)
    if status:
        query = query.filter_by(status=status)
    else:
        query = query.filter(m.Customer.status != m.CustomerStatus.ARCHIVED)
    if q:
        query = query.filter(or_(*(col.ilike(f"%{q}%") for col in
                                   (m.Customer.name, m.Customer.email, m.Customer.phone, m.Customer.tags))))
    rows = query.order_by(m.Customer.name).all()
    seen, active = svc.last_visits(db), {}
    for ms in db.query(m.Membership).filter(m.Membership.status != "ENDED"):
        active.setdefault(ms.customer_id, []).append(ms.product.name + (" (pauze)" if ms.status == "PAUSED" else ""))
    return [ser(c, "id", "name", "email", "phone", "status", "tags", memberships=", ".join(active.get(c.id, [])),
                last_visit=seen.get(c.id)) for c in rows]


@admin.post("/members")
def create_member(data: MemberIn, db=Depends(get_db)):
    check_email(db, data.email)
    c = m.Customer(**data.model_dump(), membership_type=m.SessionType.CLUB)
    c.customer_since = c.customer_since or local_date(utcnow())
    db.add(c)
    db.commit()
    return {"id": c.id}


@admin.get("/members/{id}")
def member_detail(id: int, user=Depends(auth.staff), db=Depends(get_db)):
    c = svc.get(db, m.Customer, id)
    svc.ensure_checkin_code(db, c)
    login_user = db.query(m.User).filter_by(customer_id=id).first()
    credits_ = get_valid_credits(db, id)
    bookings = db.query(m.Booking).join(m.Session).filter(m.Booking.customer_id == id) \
        .order_by(m.Session.start_time.desc()).limit(50)
    out = {
        "member": ser(c), "login": None if not login_user else ("actief" if login_user.password_hash else "uitgenodigd"),
        "memberships": [membership_out(x) for x in db.query(m.Membership).filter_by(customer_id=id)
                        .order_by(m.Membership.id.desc())],
        "credits": [ser(x, "id", "session_type", "source", "expires_at")
                    for x in sorted(credits_, key=lambda x: x.expires_at)],
        "bookings": [booking_out(b) for b in bookings],
        "checkins": [ser(x) for x in db.query(m.CheckIn).filter_by(customer_id=id)
                     .order_by(m.CheckIn.at.desc()).limit(20)],
        "messages": [ser(x) for x in db.query(m.Message).filter_by(customer_id=id)
                     .order_by(m.Message.id.desc()).limit(20)],
        "training": training_data(db, id), "invoices": [],
    }
    out["member"].pop("mollie_customer_id")
    out["member"]["mandate"] = bool(out["member"].pop("mollie_mandate_id"))
    if user.role == "OWNER":
        out["invoices"] = [invoice_out(i) for i in db.query(m.Invoice).filter_by(customer_id=id)
                           .order_by(m.Invoice.id.desc())]
    return out


@admin.patch("/members/{id}")
def update_member(id: int, data: MemberPatch, db=Depends(get_db)):
    c = svc.get(db, m.Customer, id)
    fields = data.model_dump(exclude_unset=True)
    if fields.get("status") == m.CustomerStatus.ARCHIVED and svc.current_memberships(db, id, local_date(utcnow())):
        raise HTTPException(409, "Beëindig eerst het lopende abonnement.")
    if "email" in fields and fields["email"] != c.email:
        check_email(db, data.email, id)
        login_user = db.query(m.User).filter_by(customer_id=id).first()
        if login_user:
            if not data.email or db.query(m.User).filter(m.User.email == data.email, m.User.id != login_user.id).first():
                raise HTTPException(409, "Dit e-mailadres kan niet als login worden gebruikt.")
            login_user.email = data.email
    apply(c, data)
    db.commit()
    return {}


@admin.post("/members/{id}/invite")
def invite(id: int, db=Depends(get_db)):
    c = svc.get(db, m.Customer, id)
    if not c.email or c.status == m.CustomerStatus.ARCHIVED:
        raise HTTPException(409, "Vul eerst een e-mailadres in.")
    user = db.query(m.User).filter_by(customer_id=id).first()
    if not user:
        if db.query(m.User).filter_by(email=c.email).first():
            raise HTTPException(409, "Dit e-mailadres heeft al een account.")
        user = m.User(email=c.email, role="MEMBER", customer_id=id)
        db.add(user)
        db.commit()
    name = svc.settings(db)["studio_name"]
    link, sent = mail_link(db, user, f"Je account bij {name}", f"Hoi {c.name},\n\nKies je wachtwoord voor de app:")
    return {"link": link, "sent": sent}


class CreditIn(In):
    session_type: m.SessionType
    amount: int = Field(ge=1, le=100)
    expires: date


@admin.post("/members/{id}/credits")
def add_credits(id: int, data: CreditIn, db=Depends(get_db)):
    svc.get(db, m.Customer, id)
    if data.expires < local_date(utcnow()):
        raise HTTPException(422, "Kies een vervaldatum in de toekomst.")
    svc._add_credits(db, id, data.session_type, data.amount, day_start(data.expires + timedelta(days=1)))
    db.commit()
    return {}


@admin.delete("/credits/{id}")
def remove_credit(id: int, db=Depends(get_db)):
    with svc.LOCK:
        credit = svc.get(db, m.Credit, id)
        if credit.status != m.CreditStatus.VALID:
            raise HTTPException(409, "Dit credit is al gebruikt of verlopen.")
        credit.status = m.CreditStatus.EXPIRED
        db.commit()
    return {}


class StartIn(In):
    product_id: int
    start: date
    first_billing: Optional[date] = None
    price_cents: Optional[int] = Field(None, ge=0)


@admin.post("/members/{id}/memberships", dependencies=OWNER)
def start(id: int, data: StartIn, db=Depends(get_db)):
    return membership_out(svc.start_membership(db, customer_id=id, **data.model_dump()))


class SellIn(In):
    product_id: int


@admin.post("/members/{id}/sell", dependencies=OWNER)
def sell(id: int, data: SellIn, db=Depends(get_db)):
    return invoice_out(svc.sell(db, customer_id=id, product_id=data.product_id))


@admin.post("/members/{id}/anonymize", dependencies=OWNER)
def anonymize(id: int, db=Depends(get_db)):
    svc.anonymize(db, id)
    return {}


class PauseIn(In):
    until: Optional[date] = None
    pause_billing: bool = True


class CancelIn(In):
    end: Optional[date] = None
    reason: Optional[str] = None


@admin.post("/memberships/{id}/pause", dependencies=OWNER)
def pause(id: int, data: PauseIn, db=Depends(get_db)):
    return membership_out(svc.pause_membership(db, id, data.until, data.pause_billing))


@admin.post("/memberships/{id}/resume", dependencies=OWNER)
def resume(id: int, db=Depends(get_db)):
    return membership_out(svc.resume_membership(db, id))


@admin.post("/memberships/{id}/cancel", dependencies=OWNER)
def cancel_ms(id: int, data: CancelIn, db=Depends(get_db)):
    return membership_out(svc.cancel_membership(db, id, data.end, data.reason))


@admin.post("/memberships/{id}/undo-cancel", dependencies=OWNER)
def undo(id: int, db=Depends(get_db)):
    return membership_out(svc.undo_cancel(db, id))


@admin.post("/memberships/{id}/change", dependencies=OWNER)
def change(id: int, data: SellIn, db=Depends(get_db)):
    return membership_out(svc.change_membership(db, id, data.product_id))


# --- basisgegevens

class ProductIn(In):
    name: str = Name
    description: Optional[str] = None
    kind: Literal["MEMBERSHIP", "PACK"]
    price_cents: int = Field(ge=0)
    vat_rate: Literal[0, 9, 21] = 9
    interval: Literal["MONTH", "FOUR_WEEKS"] = "MONTH"
    club_credits: int = Field(0, ge=-1, le=500)
    pt_credits: int = Field(0, ge=-1, le=500)
    validity_days: int = Field(90, ge=1, le=3650)
    min_term_months: int = Field(0, ge=0, le=12)
    notice_months: int = Field(1, ge=0, le=3)
    in_shop: bool = True
    active: bool = True

    @field_validator("pt_credits")
    @classmethod
    def some_credits(cls, v, info):
        club = info.data.get("club_credits", 0)
        if v == 0 and club == 0:
            raise ValueError("geef minstens één soort credits op")
        if info.data.get("kind") == "PACK" and -1 in (v, club):
            raise ValueError("een rittenkaart heeft een vast aantal credits")
        return v


class ActivityIn(In):
    name: str = Name
    session_type: m.SessionType
    description: Optional[str] = None
    color: str = Field("#1f6f5c", pattern="^#[0-9a-fA-F]{6}$")
    duration_min: int = Field(60, ge=5, le=600)
    capacity: int = Field(10, ge=1, le=1000)
    min_participants: int = Field(0, ge=0, le=1000)
    trial_allowed: bool = True
    active: bool = True


class LocationIn(In):
    name: str = Name
    active: bool = True


class ExerciseIn(In):
    name: str = Name
    muscle_group: Optional[str] = None
    video_url: Optional[str] = Field(None, pattern="^(https://.*)?$")


def crud(path, model, schema, write_deps):
    """Lijst, toevoegen en wijzigen voor eenvoudige basisgegevens."""
    def listing(db=Depends(get_db)):
        return [ser(x) for x in db.query(model).order_by(model.name)]

    def create(data: schema, db=Depends(get_db)):
        obj = model(**data.model_dump())
        db.add(obj)
        db.commit()
        return ser(obj)

    def update(id: int, data: schema, db=Depends(get_db)):
        obj = svc.get(db, model, id)
        if model is m.Activity and obj.session_type != data.session_type:
            raise HTTPException(409, "Het type ligt vast. Maak een nieuwe activiteit aan.")
        if model is m.Product and obj.kind != data.kind:
            raise HTTPException(409, "De soort ligt vast. Maak een nieuw product aan.")
        if model is m.Product and obj.interval != data.interval \
                and db.query(m.Membership).filter_by(product_id=id).first():
            raise HTTPException(409, "Het interval ligt vast zodra er leden zijn. Maak een nieuw product aan.")
        for k, v in data.model_dump().items():
            setattr(obj, k, v)
        db.commit()
        return ser(obj)

    admin.get(path)(listing)
    admin.post(path, dependencies=write_deps)(create)
    admin.put(path + "/{id}", dependencies=write_deps)(update)


crud("/products", m.Product, ProductIn, OWNER)
crud("/activities", m.Activity, ActivityIn, OWNER)
crud("/locations", m.Location, LocationIn, OWNER)
crud("/exercises", m.Exercise, ExerciseIn, [])


class StaffIn(In):
    name: str = Name
    email: Optional[str] = None
    role: Literal["OWNER", "TRAINER"] = "TRAINER"
    active: bool = True
    _email = field_validator("email")(valid_email)


@admin.get("/staff")
def staff_list(user=Depends(auth.staff), db=Depends(get_db)):
    users = {u.trainer_id: u for u in db.query(m.User).filter(m.User.trainer_id.isnot(None))}
    out = []
    for t in db.query(m.Trainer).order_by(m.Trainer.name):
        row, u = {"id": t.id, "name": t.name}, users.get(t.id)
        row["active"] = u.active if u else True
        if user.role == "OWNER":
            row |= {"email": u.email if u else None, "role": u.role if u else "TRAINER",
                    "login": bool(u and u.password_hash)}
        out.append(row)
    return out


@admin.post("/staff", dependencies=OWNER)
@admin.put("/staff/{id}", dependencies=OWNER)
def save_staff(data: StaffIn, id: Optional[int] = None, me=Depends(auth.owner), db=Depends(get_db)):
    t = svc.get(db, m.Trainer, id) if id else m.Trainer(name=data.name)
    u = db.query(m.User).filter_by(trainer_id=id).first() if id else None
    if data.email and db.query(m.User).filter(m.User.email == data.email, m.User.id != (u.id if u else 0)).first():
        raise HTTPException(409, "Dit e-mailadres heeft al een account.")
    if u and not data.email:
        raise HTTPException(409, "Een medewerker met login moet een e-mailadres houden.")
    if u and u.id == me.id and (data.role != "OWNER" or not data.active):
        raise HTTPException(409, "Je kunt je eigen eigenaarsrechten niet intrekken.")
    t.name = data.name
    db.add(t)
    db.flush()
    if data.email:
        if not u:
            u = m.User(trainer_id=t.id)
            db.add(u)
        u.email, u.role, u.active = data.email, data.role, data.active
    db.commit()
    return {"id": t.id}


@admin.post("/staff/{id}/invite", dependencies=OWNER)
def invite_staff(id: int, db=Depends(get_db)):
    user = db.query(m.User).filter_by(trainer_id=id, active=True).first()
    if not user:
        raise HTTPException(409, "Vul eerst een e-mailadres in bij deze medewerker.")
    link, sent = mail_link(db, user, "Je medewerkersaccount", "Kies je wachtwoord via deze link:")
    return {"link": link, "sent": sent}


# --- rooster

class SessionIn(In):
    activity_id: int
    start: datetime
    duration_min: Optional[int] = Field(None, ge=5, le=600)
    capacity: Optional[int] = Field(None, ge=1, le=1000)
    trainer_id: Optional[int] = None
    location_id: Optional[int] = None
    note: Optional[str] = None


class SessionPatch(In):
    capacity: Optional[int] = Field(None, ge=1, le=1000)
    trainer_id: Optional[int] = None
    location_id: Optional[int] = None
    note: Optional[str] = None


class SeriesIn(In):
    activity_id: int
    weekday: int = Field(ge=0, le=6)
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    duration_min: int = Field(ge=5, le=600)
    capacity: int = Field(ge=1, le=1000)
    trainer_id: Optional[int] = None
    location_id: Optional[int] = None
    start_date: date
    end_date: Optional[date] = None


def check_refs(db, data):
    if data.trainer_id:
        svc.get(db, m.Trainer, data.trainer_id)
    if data.location_id:
        svc.get(db, m.Location, data.location_id)


@admin.get("/sessions")
def admin_sessions(start: date, end: date, db=Depends(get_db)):
    rows, booked, waiting = sessions_between(db, start, end)
    return [session_out(s, booked.get(s.id, 0), waiting.get(s.id, 0)) for s in rows]


@admin.post("/sessions")
def create_session(data: SessionIn, db=Depends(get_db)):
    check_refs(db, data)
    s = svc.create_session(db, **(data.model_dump() | {"start": to_utc(data.start)}))
    db.commit()
    return {"id": s.id}


@admin.get("/sessions/{id}")
def session_detail(id: int, db=Depends(get_db)):
    s = svc.get(db, m.Session, id)
    bookings = [b for b in s.bookings if not b.status.value.startswith("CANCELLED")]
    waitlist = db.query(m.WaitlistEntry).filter_by(session_id=id).order_by(m.WaitlistEntry.created_at)
    return session_out(s, svc.booked_counts(db, [id]).get(id, 0)) | {
        "bookings": [booking_out(b) for b in bookings],
        "waitlist": [{"customer_id": w.customer_id, "customer": w.customer.name} for w in waitlist]}


@admin.patch("/sessions/{id}")
def update_session(id: int, data: SessionPatch, db=Depends(get_db)):
    check_refs(db, data)
    with svc.LOCK:
        s = svc.get(db, m.Session, id)
        if data.capacity is None:
            data.capacity = s.capacity
        if data.capacity < svc.booked_counts(db, [id]).get(id, 0):
            raise HTTPException(409, "Er zijn meer deelnemers dan dit aantal plekken.")
        apply(s, data)
        s.capacity = data.capacity
        db.commit()
        svc.promote_waitlist(db, id)
    return {}


@admin.post("/sessions/{id}/cancel")
def cancel_session(id: int, db=Depends(get_db)):
    svc.cancel_session(db, id)
    return {}


class CustomerRef(In):
    customer_id: int


@admin.post("/sessions/{id}/book")
def staff_book(id: int, data: CustomerRef, db=Depends(get_db)):
    svc.book(db, customer_id=data.customer_id, session_id=id, by_staff=True)
    return {}


class BookingAction(In):
    refund: bool = True


@admin.post("/bookings/{id}/cancel")
def staff_cancel(id: int, data: BookingAction, db=Depends(get_db)):
    svc.cancel_by_staff(db, id, data.refund)
    return {}


class AttendanceIn(In):
    status: Literal["BOOKED", "COMPLETED", "NO_SHOW"]


@admin.post("/bookings/{id}/attendance")
def attendance(id: int, data: AttendanceIn, db=Depends(get_db)):
    svc.set_attendance(db, id, data.status)
    return {}


@admin.get("/series")
def series_list(db=Depends(get_db)):
    today = local_date(utcnow())
    rows = db.query(m.Series).filter(or_(m.Series.end_date.is_(None), m.Series.end_date >= today))
    return [ser(s, activity=s.activity.name, trainer=s.trainer.name if s.trainer else None,
                location=s.location.name if s.location else None)
            for s in rows.order_by(m.Series.weekday, m.Series.time)]


@admin.post("/series")
def create_series(data: SeriesIn, db=Depends(get_db)):
    check_refs(db, data)
    a = svc.get(db, m.Activity, data.activity_id)
    if a.session_type == m.SessionType.PT and not data.trainer_id:
        raise HTTPException(422, "Kies een trainer voor PT-tijdsloten.")
    db.add(m.Series(**data.model_dump()))
    db.commit()
    svc.generate_series(db)
    return {}


class EndSeries(In):
    last_day: date


@admin.post("/series/{id}/end")
def end_series(id: int, data: EndSeries, db=Depends(get_db)):
    svc.end_series(db, id, data.last_day)
    return {}


# --- financiën

@admin.get("/invoices", dependencies=OWNER)
def invoices(status: str = "", q: str = "", db=Depends(get_db)):
    query = db.query(m.Invoice).join(m.Customer)
    if status == "UNPAID":
        query = query.filter(m.Invoice.status.in_(["OPEN", "PENDING", "FAILED"]))
    elif status:
        query = query.filter(m.Invoice.status == status)
    if q:
        query = query.filter(or_(m.Customer.name.ilike(f"%{q}%"), m.Invoice.number.ilike(f"%{q}%")))
    return [invoice_out(i) for i in query.order_by(m.Invoice.id.desc()).limit(500)]


class InvoiceIn(In):
    customer_id: int
    description: str = Name
    total_cents: int = Field(gt=0)
    vat_rate: Literal[0, 9, 21] = 21


@admin.post("/invoices", dependencies=OWNER)
def create_invoice(data: InvoiceIn, db=Depends(get_db)):
    svc.get(db, m.Customer, data.customer_id)
    with svc.LOCK:
        inv = svc.make_invoice(db, today=local_date(utcnow()), **data.model_dump())
        db.commit()
    return invoice_out(inv)


class PaidIn(In):
    method: Literal["pin", "contant", "overboeking"]


@admin.post("/invoices/{id}/paid", dependencies=OWNER)
def paid(id: int, data: PaidIn, db=Depends(get_db)):
    return invoice_out(svc.mark_paid(db, id, data.method))


@admin.post("/invoices/{id}/failed", dependencies=OWNER)
def failed(id: int, db=Depends(get_db)):
    return invoice_out(svc.mark_failed(db, id, "Handmatig gemarkeerd als mislukt"))


@admin.post("/invoices/{id}/credit", dependencies=OWNER)
def credit(id: int, db=Depends(get_db)):
    return invoice_out(svc.credit_invoice(db, id))


@admin.post("/invoices/{id}/remind", dependencies=OWNER)
def remind(id: int, db=Depends(get_db)):
    i = svc.get(db, m.Invoice, id)
    if i.status not in ("OPEN", "FAILED"):
        raise HTTPException(409, "Deze factuur staat niet open.")
    iban = svc.settings(db)["iban"]
    svc.message(db, i.customer_id, "payment", f"Herinnering: factuur {i.number}",
                f"Factuur {i.number} van {euro(i.total_cents)} staat nog open. Je kunt betalen via de app"
                + (f" of overmaken naar {iban} onder vermelding van het factuurnummer." if iban else "."))
    db.commit()
    return {}


@admin.post("/invoices/{id}/collect", dependencies=OWNER)
def collect(id: int, db=Depends(get_db)):
    integrations.create_payment(db, svc.get(db, m.Invoice, id), recurring=True)
    return {}


def csv_response(name, header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(header)
    for row in rows:
        # Voorkomt dat Excel ledeninvoer als formule uitvoert.
        w.writerow(["'" + x if isinstance(x, str) and x[:1] in ("=", "+", "-", "@", "\t", "\r") else x for x in row])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


def amount(cents):

    return float(cents) / 100


@admin.get("/export/invoices.csv", dependencies=OWNER)
def export_invoices(db=Depends(get_db)):
    def rows():
        for i in db.query(m.Invoice).order_by(m.Invoice.id):
            vat = vat_part(i)
            yield [i.number, i.invoice_date, i.due_date, i.customer.name, i.description, amount(i.total_cents - vat),
                   i.vat_rate, amount(vat), amount(i.total_cents), i.status, i.method or "",
                   local_date(i.paid_at) if i.paid_at else ""]
    return csv_response("facturen.csv", ["factuurnummer", "datum", "vervaldatum", "klant", "omschrijving", "excl_btw",
                                         "btw_percentage", "btw", "totaal", "status", "methode", "betaald_op"], rows())


@admin.get("/export/members.csv", dependencies=OWNER)
def export_members(db=Depends(get_db)):
    cols = ["name", "email", "phone", "birth_date", "address", "postcode", "city", "customer_since", "status", "tags"]
    return csv_response("leden.csv", ["naam", "email", "telefoon", "geboortedatum", "adres", "postcode", "plaats",
                                      "klant_sinds", "status", "tags"],
                        ([val(getattr(c, x)) or "" for x in cols] for c in db.query(m.Customer).order_by(m.Customer.name)))


class ImportIn(In):
    text: str = Field(max_length=5_000_000)


@admin.post("/import/members", dependencies=OWNER)
def import_members(data: ImportIn, db=Depends(get_db)):
    """Alleen leden en restcredits. Abonnementen start je bewust zelf, want die gaan factureren."""
    text = data.text.lstrip("\ufeff")
    first = text.splitlines()[0] if text.strip() else ""
    reader = csv.DictReader(io.StringIO(text), delimiter=";" if first.count(";") > first.count(",") else ",")
    if "naam" not in (reader.fieldnames or []):
        raise HTTPException(422, "De eerste regel moet kolomnamen bevatten, met in elk geval 'naam'.")
    today, added, skipped = local_date(utcnow()), 0, []
    for n, row in enumerate(reader, start=2):
        cell = {k: (v or "").strip() for k, v in row.items() if k and not isinstance(v, list)}

        def parse(key):
            v = cell.get(key)
            if not v:
                return None
            return datetime.strptime(v, "%Y-%m-%d" if v[4:5] == "-" else "%d-%m-%Y").date()
        try:
            if not cell.get("naam"):
                raise ValueError("naam ontbreekt")
            email = valid_email(cell.get("email"))
            if email and db.query(m.Customer).filter(func.lower(m.Customer.email) == email).first():
                raise ValueError("e-mailadres bestaat al")
            product, left = cell.get("product", "").lower(), int(cell.get("resterende_credits") or 0)
            if not 0 <= left <= 500:
                raise ValueError("ongeldig aantal resterende credits")
            kinds = {"clubtraining": m.SessionType.CLUB, "club": m.SessionType.CLUB, "pt": m.SessionType.PT,
                     "personal training": m.SessionType.PT}
            if left and product not in kinds:
                raise ValueError("credits zonder herkenbaar product (Clubtraining of PT)")
            status = {"inactief": m.CustomerStatus.INACTIVE, "lead": m.CustomerStatus.LEAD}.get(
                cell.get("status", "").lower(), m.CustomerStatus.ACTIVE)
            c = m.Customer(name=cell["naam"], email=email, phone=cell.get("telefoon") or None, status=status,
                           birth_date=parse("geboortedatum"), address=cell.get("adres") or None,
                           postcode=cell.get("postcode") or None, city=cell.get("plaats") or None,
                           tags=cell.get("tags") or None, customer_since=parse("klant_sinds") or today,
                           membership_type=kinds.get(product, m.SessionType.CLUB), source="Import")
            db.add(c)
            db.flush()
            if left:
                svc._add_credits(db, c.id, kinds[product], left, day_start(today + timedelta(days=31)))
            db.commit()
            added += 1
        except ValueError as exc:
            db.rollback()
            skipped.append(f"Regel {n}: {exc}")
    return {"added": added, "skipped": skipped}


# --- check-in, training, berichten, rapportage

class CheckInIn(In):
    code: Optional[str] = None
    customer_id: Optional[int] = None


def checkin_out(x):
    return ser(x, name=x.customer.name)


@admin.post("/checkin")
def checkin(data: CheckInIn, user=Depends(auth.staff), db=Depends(get_db)):
    entry = svc.check_in(db, code=data.code, customer_id=data.customer_id)
    failed_ = db.query(m.Invoice).filter_by(customer_id=entry.customer_id, status="FAILED").count()
    return checkin_out(entry) | {"payment_issue": bool(failed_)}


@admin.get("/checkins")
def checkins(db=Depends(get_db)):
    return [checkin_out(x) for x in db.query(m.CheckIn).order_by(m.CheckIn.id.desc()).limit(50)]


class PlanItem(In):
    exercise_id: int
    sets: int = Field(3, ge=1, le=50)
    reps: str = Field("10", max_length=30)
    kg: Optional[float] = Field(None, ge=0, le=1000)
    note: Optional[str] = Field(None, max_length=300)


class PlanIn(In):
    name: str = Name
    customer_id: Optional[int] = None
    notes: Optional[str] = None
    items: list[PlanItem] = Field(min_length=1, max_length=50)
    active: bool = True


@admin.get("/plans")
def templates(db=Depends(get_db)):
    return [ser(p) for p in db.query(m.WorkoutPlan).filter_by(customer_id=None, active=True).order_by(m.WorkoutPlan.name)]


@admin.post("/plans")
@admin.put("/plans/{id}")
def save_plan(data: PlanIn, id: Optional[int] = None, db=Depends(get_db)):
    if data.customer_id:
        svc.get(db, m.Customer, data.customer_id)
    p = svc.get(db, m.WorkoutPlan, id) if id else m.WorkoutPlan(created_at=utcnow())
    if id and p.customer_id != data.customer_id:
        raise HTTPException(409, "Dit schema hoort bij een ander lid.")
    apply(p, data)
    db.add(p)
    if data.customer_id and not id:
        svc.message(db, data.customer_id, "training", "Nieuw trainingsschema",
                    f"Je trainer heeft het schema '{data.name}' voor je klaargezet.")
    db.commit()
    return {"id": p.id}


@admin.get("/training-logs")
def recent_logs(db=Depends(get_db)):
    rows = db.query(m.WorkoutLog).order_by(m.WorkoutLog.id.desc()).limit(50)
    return [ser(x, customer=x.customer.name, plan=x.plan.name if x.plan else None) for x in rows]


class MeasurementIn(In):
    date: date
    weight_kg: Optional[float] = Field(None, gt=0, le=500)
    fat_pct: Optional[float] = Field(None, gt=0, le=80)
    waist_cm: Optional[float] = Field(None, gt=0, le=300)


def add_measurement(db, customer_id, data):
    if data.weight_kg is data.fat_pct is data.waist_cm is None:
        raise HTTPException(422, "Vul minstens één meting in.")
    db.add(m.Measurement(customer_id=customer_id, **data.model_dump()))
    db.commit()
    return {}


@admin.post("/members/{id}/measurements")
def staff_measurement(id: int, data: MeasurementIn, db=Depends(get_db)):
    svc.get(db, m.Customer, id)
    return add_measurement(db, id, data)


@admin.get("/messages")
def messages(db=Depends(get_db)):
    return [ser(x, customer=x.customer.name)
            for x in db.query(m.Message).order_by(m.Message.id.desc()).limit(100)]


class CampaignIn(In):
    segment: Literal["active", "leads", "inactive", "risk", "session"]
    session_id: Optional[int] = None
    tag: Optional[str] = None
    marketing: bool = True
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10_000)
    preview: bool = False


@admin.post("/campaigns", dependencies=OWNER)
def campaign(data: CampaignIn, db=Depends(get_db)):
    """Marketing gaat alleen naar leden die daar toestemming voor gaven."""
    q = db.query(m.Customer).filter(m.Customer.status != m.CustomerStatus.ARCHIVED)
    if data.segment == "risk":
        q = q.filter(m.Customer.id.in_([r["id"] for r in svc.at_risk(db)]))
    elif data.segment == "session":
        svc.get(db, m.Session, data.session_id)
        q = q.filter(m.Customer.id.in_(db.query(m.Booking.customer_id).filter_by(
            session_id=data.session_id, status=m.BookingStatus.BOOKED)))
    else:
        q = q.filter_by(status={"active": m.CustomerStatus.ACTIVE, "leads": m.CustomerStatus.LEAD,
                                "inactive": m.CustomerStatus.INACTIVE}[data.segment])
    if data.marketing:
        q = q.filter(m.Customer.marketing_opt_in.is_(True))
    targets = q.all()
    if data.tag:
        targets = [c for c in targets if data.tag.lower() in [t.strip().lower() for t in (c.tags or "").split(",")]]
    if not data.preview:
        for c in targets:
            svc.message(db, c.id, "campaign", data.subject, data.body)
        db.commit()
    return {"count": len(targets)}


@admin.get("/dashboard")
def dashboard(user=Depends(auth.staff), db=Depends(get_db)):
    now, today = utcnow(), local_date(utcnow())
    rows, booked, waiting = sessions_between(db, today, today)
    seven = db.query(m.Customer).filter_by(status=m.CustomerStatus.LEAD).order_by(m.Customer.id.desc()).limit(8)
    out = {"today": [session_out(s, booked.get(s.id, 0), waiting.get(s.id, 0)) for s in rows if not s.cancelled_at],
           "leads": [ser(c, "id", "name", "customer_since", "source") for c in seven],
           "at_risk": [r | {"last_visit": val(r["last_visit"])} for r in svc.at_risk(db, now)[:8]],
           "active_members": db.query(m.Customer).filter_by(status=m.CustomerStatus.ACTIVE).count(),
           "checkins_today": db.query(m.CheckIn).filter(m.CheckIn.at >= day_start(today),
                                                        m.CheckIn.allowed.is_(True)).count()}
    if user.role == "OWNER":
        rep = svc.reports(db, now)
        out |= {k: rep[k] for k in ("mrr_cents", "unpaid_cents", "failed_count")}
    return out


@admin.get("/reports", dependencies=OWNER)
def reports(db=Depends(get_db)):
    r = svc.reports(db)
    r["revenue"] = [{"month": val(x["month"]), "cents": x["cents"]} for x in r["revenue"]]
    r["at_risk"] = [x | {"last_visit": val(x["last_visit"])} for x in r["at_risk"]]
    return r


@admin.get("/settings", dependencies=OWNER)
def get_settings(db=Depends(get_db)):
    return svc.settings(db)


class SettingsIn(In):
    studio_name: str = Name
    address: str = ""
    email: str = ""
    phone: str = ""
    kvk: str = ""
    vat_number: str = ""
    iban: str = ""
    color: str = Field(pattern="^#[0-9a-fA-F]{6}$")
    payment_days: int = Field(ge=0, le=90)
    auto_reminder: bool
    auto_trial_followup: bool
    auto_inactive: bool
    inactive_days: int = Field(ge=3, le=365)
    auto_birthday: bool


@admin.put("/settings", dependencies=OWNER)
def put_settings(data: SettingsIn, db=Depends(get_db)):
    for k, v in data.model_dump().items():
        db.merge(m.Setting(key=k, value=v))
    db.commit()
    return {}


# --------------------------------------------------------------------- leden

my = APIRouter(prefix="/api/my")


@my.get("/overview")
def overview(c=Depends(auth.member), db=Depends(get_db)):
    now = utcnow()
    credits_ = get_valid_credits(db, c.id)
    bookings = db.query(m.Booking).join(m.Session).filter(
        m.Booking.customer_id == c.id, m.Booking.status == m.BookingStatus.BOOKED, m.Session.end_time >= now) \
        .order_by(m.Session.start_time)
    out = []
    for b in bookings:
        w = get_cancellation_window(db, b.id, now)
        out.append(booking_out(b) | {"can_cancel": w["can_cancel"], "deadline_hours": w["deadline_hours"],
                                     "trainer": b.session.trainer.name if b.session.trainer else None})
    groups = {}
    for x in credits_:
        g = groups.setdefault(x.session_type.value, {"type": x.session_type.value, "count": 0, "soonest": x.expires_at})
        g["count"] += 1
        g["soonest"] = min(g["soonest"], x.expires_at)
    return {
        "profile": ser(c, "name", "email", "phone", "birth_date", "address", "postcode", "city", "emergency_contact",
                       "marketing_opt_in"),
        "credits": [{k: val(v) for k, v in g.items()} for g in groups.values()],
        "memberships": [membership_out(x) for x in svc.current_memberships(db, c.id, local_date(now))],
        "bookings": out,
        "messages": [ser(x, "id", "subject", "body", "created_at") for x in db.query(m.Message)
                     .filter_by(customer_id=c.id).order_by(m.Message.id.desc()).limit(20)]}


class ProfileIn(In):
    phone: Optional[str] = Field(None, max_length=30)
    address: Optional[str] = Field(None, max_length=200)
    postcode: Optional[str] = Field(None, max_length=20)
    city: Optional[str] = Field(None, max_length=100)
    emergency_contact: Optional[str] = Field(None, max_length=200)
    marketing_opt_in: bool = False


@my.patch("/profile")
def my_profile(data: ProfileIn, c=Depends(auth.member), db=Depends(get_db)):
    apply(c, data)
    db.commit()
    return {}


@my.get("/qr.svg")
def qr(c=Depends(auth.member), db=Depends(get_db)):
    buf = io.BytesIO()
    segno.make(svc.ensure_checkin_code(db, c), error="m").save(buf, kind="svg", scale=8, border=2, light="white")
    return Response(buf.getvalue(), media_type="image/svg+xml")


@my.get("/sessions")
def my_sessions(start: date, c=Depends(auth.member), db=Depends(get_db)):
    now = utcnow()
    rows, booked, _ = sessions_between(db, start, start + timedelta(days=6))
    mine = {b.session_id: b.id for b in db.query(m.Booking).filter_by(customer_id=c.id, status=m.BookingStatus.BOOKED)}
    waits = {w.session_id for w in db.query(m.WaitlistEntry).filter_by(customer_id=c.id)}
    return [session_out(s, booked.get(s.id, 0)) | {"mine": s.id in mine, "waitlisted": s.id in waits,
                                                   "waitlist": s.waitlist_enabled is not False}
            for s in rows if s.is_open and s.start_time > now]


@my.post("/sessions/{id}/book")
def my_book(id: int, c=Depends(auth.member), db=Depends(get_db)):
    svc.book(db, customer_id=c.id, session_id=id)
    return {}


@my.post("/sessions/{id}/waitlist")
def my_waitlist(id: int, c=Depends(auth.member), db=Depends(get_db)):
    svc.join_waitlist(db, c.id, id)
    return {}


@my.delete("/sessions/{id}/waitlist")
def leave_waitlist(id: int, c=Depends(auth.member), db=Depends(get_db)):
    db.query(m.WaitlistEntry).filter_by(session_id=id, customer_id=c.id).delete()
    db.commit()
    return {}


def own(db, model, id, c):
    obj = svc.get(db, model, id)
    if obj.customer_id != c.id:
        raise NotFoundError("Dit onderdeel bestaat niet (meer).")
    return obj


@my.post("/bookings/{id}/cancel")
def my_cancel(id: int, c=Depends(auth.member), db=Depends(get_db)):
    own(db, m.Booking, id, c)
    svc.cancel_by_member(db, id)
    return {}


@my.get("/shop")
def shop(c=Depends(auth.member), db=Depends(get_db)):
    invs = db.query(m.Invoice).filter_by(customer_id=c.id).order_by(m.Invoice.id.desc())
    return {"products": [ser(p) for p in db.query(m.Product).filter_by(active=True, in_shop=True)
                         .order_by(m.Product.kind, m.Product.price_cents)],
            "invoices": [ser(i, "id", "number", "description", "total_cents", "invoice_date", "due_date", "status")
                         for i in invs]}


@my.post("/buy")
def buy(data: SellIn, c=Depends(auth.member), db=Depends(get_db)):
    return {"id": svc.sell(db, customer_id=c.id, product_id=data.product_id, in_app=True).id}


@my.post("/invoices/{id}/pay")
def pay(id: int, c=Depends(auth.member), db=Depends(get_db)):
    return {"url": integrations.create_payment(db, own(db, m.Invoice, id, c))}


@my.post("/memberships/{id}/cancel")
def my_cancel_membership(id: int, c=Depends(auth.member), db=Depends(get_db)):
    ms = own(db, m.Membership, id, c)
    if ms.end_date:
        raise HTTPException(409, "Dit abonnement is al opgezegd.")
    return {"end_date": val(svc.cancel_membership(db, id, reason="Opgezegd via de app").end_date)}


@my.get("/training")
def my_training(c=Depends(auth.member), db=Depends(get_db)):
    data = training_data(db, c.id)
    data["plans"] = [p for p in data["plans"] if p["active"]]
    return data


class SetIn(In):
    reps: int = Field(ge=0, le=10_000)
    kg: Optional[float] = Field(None, ge=0, le=1000)


class EntryIn(In):
    exercise_id: int
    sets: list[SetIn] = Field(min_length=1, max_length=50)


class LogIn(In):
    plan_id: Optional[int] = None
    date: date
    note: Optional[str] = Field(None, max_length=2000)
    entries: list[EntryIn] = Field(min_length=1, max_length=50)


@my.post("/training-logs")
def add_log(data: LogIn, c=Depends(auth.member), db=Depends(get_db)):
    if data.plan_id:
        own(db, m.WorkoutPlan, data.plan_id, c)
    db.add(m.WorkoutLog(customer_id=c.id, **data.model_dump()))
    db.commit()
    return {}


@my.post("/measurements")
def my_measurement(data: MeasurementIn, c=Depends(auth.member), db=Depends(get_db)):
    return add_measurement(db, c.id, data)


for router in (public, admin, my):
    app.include_router(router)


# ------------------------------------------------------------------ pagina's

def vat_part(i) -> int:
    return round(i.total_cents * i.vat_rate / (100 + i.vat_rate))


@app.get("/factuur/{id}", response_class=HTMLResponse)
def invoice_page(id: int, user=Depends(auth.current_user), db=Depends(get_db)):
    i = svc.get(db, m.Invoice, id)
    if user.role != "OWNER" and (user.role != "MEMBER" or user.customer_id != i.customer_id):
        raise HTTPException(404, "Niet gevonden")
    conf, vat, c, e = svc.settings(db), vat_part(i), i.customer, html.escape
    sender = "<br>".join(e(x) for x in (conf["studio_name"], conf["address"], conf["email"],
                                       conf["kvk"] and f"KvK {conf['kvk']}",
                                       conf["vat_number"] and f"Btw-nr. {conf['vat_number']}") if x)
    to = "<br>".join(e(x) for x in (c.name, c.address, " ".join(filter(None, (c.postcode, c.city)))) if x)
    if i.status == "PAID":
        footer = "Deze factuur is betaald."
    elif i.credit_for_id or i.status == "CREDITED":
        footer = "Deze factuur is verrekend."
    else:
        footer = f"Graag betalen vóór {i.due_date:%d-%m-%Y}" + (f" op {e(conf['iban'])}." if conf["iban"] else ".")
    kind = "Creditfactuur" if i.credit_for_id else "Factuur"
    return f"""<!doctype html><html lang="nl"><meta charset="utf-8"><title>{kind} {e(i.number)}</title>
<link rel="stylesheet" href="/static/style.css"><body class="invoice"><header><h1>{kind}</h1><p>{sender}</p></header>
<section><p>{to}</p><p>Nummer {e(i.number)}<br>Datum {i.invoice_date:%d-%m-%Y}</p></section>
<table><tr><th>Omschrijving</th><th class="num">Bedrag</th></tr>
<tr><td>{e(i.description)}</td><td class="num">{euro(i.total_cents - vat)}</td></tr>
<tr><td>Btw {i.vat_rate}%</td><td class="num">{euro(vat)}</td></tr>
<tr><th>Totaal</th><th class="num">{euro(i.total_cents)}</th></tr></table><p>{footer}</p></body></html>"""


def page(name):
    return lambda: FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})


for path, name in {"/login": "login.html", "/beheer": "admin.html", "/app": "member.html", "/widget": "widget.html",
                   "/manifest.webmanifest": "manifest.webmanifest"}.items():
    app.get(path, include_in_schema=False)(page(name))


@app.get("/")
def home(user=Depends(auth.optional_user)):
    return RedirectResponse("/login" if not user else "/app" if user.role == "MEMBER" else "/beheer")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
