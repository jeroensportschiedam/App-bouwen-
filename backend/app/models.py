"""SQLAlchemy datamodel voor de creditpool-engine (sectie 2)."""
import enum

from sqlalchemy import JSON, Boolean, Column, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()


class SessionType(str, enum.Enum):
    CLUB = "CLUB"
    PT = "PT"


class CustomerStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    LEAD = "LEAD"
    ARCHIVED = "ARCHIVED"


class CreditStatus(str, enum.Enum):
    VALID = "VALID"
    USED = "USED"
    EXPIRED = "EXPIRED"


class CreditSource(str, enum.Enum):
    GRANT = "GRANT"
    REFUND = "REFUND"
    IMPORT = "IMPORT"


class BookingStatus(str, enum.Enum):
    BOOKED = "BOOKED"
    CANCELLED_ON_TIME = "CANCELLED_ON_TIME"
    # Door de studio uitgeschreven zonder teruggave van het credit.
    CANCELLED_NO_REFUND = "CANCELLED_NO_REFUND"
    NO_SHOW = "NO_SHOW"
    COMPLETED = "COMPLETED"


class Customer(Base):
    __tablename__ = "customers"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    email = Column(String, nullable=True)
    phone = Column(String, nullable=True)
    customer_since = Column(Date, nullable=True)
    membership_type = Column(SAEnum(SessionType), nullable=False)
    status = Column(SAEnum(CustomerStatus), nullable=False, default=CustomerStatus.ACTIVE)

    birth_date = Column(Date)
    address = Column(String)
    postcode = Column(String)
    city = Column(String)
    emergency_contact = Column(String)
    notes = Column(Text)  # intern, nooit zichtbaar voor het lid
    tags = Column(String)  # kommagescheiden
    source = Column(String)
    marketing_opt_in = Column(Boolean, default=False)
    checkin_code = Column(String, index=True)
    mollie_customer_id = Column(String)
    mollie_mandate_id = Column(String)

    credits = relationship("Credit", back_populates="customer")
    bookings = relationship("Booking", back_populates="customer")


class Trainer(Base):
    __tablename__ = "trainers"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)


class Session(Base):
    """Eén bookbaar moment: een clubles uit de vaste reeks, of een PT-slot
    dat een trainer expliciet beschikbaar heeft gezet."""

    __tablename__ = "sessions"

    id = Column(Integer, primary_key=True)
    session_type = Column(SAEnum(SessionType), nullable=False)
    trainer_id = Column(Integer, ForeignKey("trainers.id"), nullable=True)
    start_time = Column(DateTime, nullable=False)
    end_time = Column(DateTime, nullable=False)
    capacity = Column(Integer, nullable=False, default=1)
    is_open = Column(Boolean, nullable=False, default=True)
    activity_id = Column(Integer, ForeignKey("activities.id"))
    location_id = Column(Integer, ForeignKey("locations.id"))
    series_id = Column(Integer, ForeignKey("series.id"))
    min_participants = Column(Integer, default=0)
    waitlist_enabled = Column(Boolean, default=True)
    cancelled_at = Column(DateTime)
    note = Column(String)

    activity = relationship("Activity")
    location = relationship("Location")
    trainer = relationship("Trainer")
    bookings = relationship("Booking", back_populates="session")


class Credit(Base):
    __tablename__ = "credits"

    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    session_type = Column(SAEnum(SessionType), nullable=False)
    status = Column(SAEnum(CreditStatus), nullable=False, default=CreditStatus.VALID)
    source = Column(SAEnum(CreditSource), nullable=False)
    granted_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    # Alleen gezet voor credits die zijn ontstaan uit een op-tijd afmelding.
    refunded_from_booking_id = Column(Integer, ForeignKey("bookings.id"), nullable=True)
    membership_id = Column(Integer, ForeignKey("memberships.id"))
    # Automatisch aangemaakt bij een boeking op een onbeperkt abonnement.
    unlimited = Column(Boolean, default=False)

    customer = relationship("Customer", back_populates="credits")


class Booking(Base):
    __tablename__ = "bookings"

    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=False)
    credit_id = Column(Integer, ForeignKey("credits.id"), nullable=False)
    status = Column(SAEnum(BookingStatus), nullable=False, default=BookingStatus.BOOKED)
    booked_at = Column(DateTime, nullable=False)
    cancelled_at = Column(DateTime, nullable=True)

    customer = relationship("Customer", back_populates="bookings")
    session = relationship("Session", back_populates="bookings")


# --------------------------------------------------------------------------
# Ledenbeheer (app/server.py). Alle DateTime-kolommen zijn UTC zonder tzinfo,
# alle bedragen zijn centen inclusief btw.
# --------------------------------------------------------------------------

UNLIMITED = -1  # waarde voor Product.club_credits / pt_credits


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    email = Column(String, nullable=False, unique=True)
    password_hash = Column(String)  # leeg tot de uitnodiging is geaccepteerd
    role = Column(String, nullable=False)  # OWNER, TRAINER, MEMBER
    active = Column(Boolean, nullable=False, default=True)
    customer_id = Column(Integer, ForeignKey("customers.id"))
    trainer_id = Column(Integer, ForeignKey("trainers.id"))
    customer = relationship("Customer")
    trainer = relationship("Trainer")


class AuthToken(Base):
    """Inlogsessies (LOGIN) en eenmalige wachtwoordlinks (PASSWORD); alleen de hash wordt bewaard."""

    __tablename__ = "auth_tokens"
    id = Column(Integer, primary_key=True)
    token_hash = Column(String, nullable=False, unique=True)
    kind = Column(String, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    user = relationship("User")


class Setting(Base):
    __tablename__ = "settings"
    key = Column(String, primary_key=True)
    value = Column(JSON)


class Location(Base):
    __tablename__ = "locations"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    active = Column(Boolean, nullable=False, default=True)


class Activity(Base):
    __tablename__ = "activities"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    session_type = Column(SAEnum(SessionType), nullable=False)
    description = Column(Text)
    color = Column(String, nullable=False, default="#2a6f62")
    duration_min = Column(Integer, nullable=False, default=60)
    capacity = Column(Integer, nullable=False, default=10)
    min_participants = Column(Integer, nullable=False, default=0)
    trial_allowed = Column(Boolean, nullable=False, default=True)
    active = Column(Boolean, nullable=False, default=True)


class Series(Base):
    """Wekelijks terugkerende les; sessies worden vooruit gegenereerd."""

    __tablename__ = "series"
    id = Column(Integer, primary_key=True)
    activity_id = Column(Integer, ForeignKey("activities.id"), nullable=False)
    trainer_id = Column(Integer, ForeignKey("trainers.id"))
    location_id = Column(Integer, ForeignKey("locations.id"))
    weekday = Column(Integer, nullable=False)  # 0 = maandag
    time = Column(String, nullable=False)  # lokale tijd HH:MM
    duration_min = Column(Integer, nullable=False)
    capacity = Column(Integer, nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date)
    generated_until = Column(Date)
    activity = relationship("Activity")
    trainer = relationship("Trainer")
    location = relationship("Location")


class WaitlistEntry(Base):
    __tablename__ = "waitlist"
    __table_args__ = (UniqueConstraint("session_id", "customer_id"),)
    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=False)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    created_at = Column(DateTime, nullable=False)
    customer = relationship("Customer")
    session = relationship("Session")


class Product(Base):
    """Abonnement (MEMBERSHIP) of rittenkaart (PACK). Kan Club- en PT-credits combineren."""

    __tablename__ = "products"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    description = Column(Text)
    kind = Column(String, nullable=False)
    price_cents = Column(Integer, nullable=False)
    vat_rate = Column(Integer, nullable=False, default=9)
    interval = Column(String, nullable=False, default="MONTH")  # MONTH of FOUR_WEEKS
    club_credits = Column(Integer, nullable=False, default=0)
    pt_credits = Column(Integer, nullable=False, default=0)
    validity_days = Column(Integer, nullable=False, default=90)  # alleen PACK
    min_term_months = Column(Integer, nullable=False, default=0)
    notice_months = Column(Integer, nullable=False, default=1)
    in_shop = Column(Boolean, nullable=False, default=True)
    active = Column(Boolean, nullable=False, default=True)


class Membership(Base):
    __tablename__ = "memberships"
    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    product_id = Column(Integer, ForeignKey("products.id"), nullable=False)
    next_product_id = Column(Integer, ForeignKey("products.id"))  # wijziging per volgende periode
    status = Column(String, nullable=False, default="ACTIVE")  # ACTIVE, PAUSED, ENDED
    price_cents = Column(Integer, nullable=False)
    start_date = Column(Date, nullable=False)
    end_date = Column(Date)  # eerste dag zonder abonnement
    # Periode n start op anchor_date + n intervallen; zo verschuift de 31e niet.
    anchor_date = Column(Date, nullable=False)
    period_no = Column(Integer, nullable=False, default=0)
    paused_from = Column(Date)
    paused_until = Column(Date)
    pause_billing = Column(Boolean, nullable=False, default=True)
    cancelled_on = Column(Date)
    cancel_reason = Column(String)
    customer = relationship("Customer")
    product = relationship("Product", foreign_keys=[product_id])
    next_product = relationship("Product", foreign_keys=[next_product_id])


class Invoice(Base):
    __tablename__ = "invoices"
    id = Column(Integer, primary_key=True)
    number = Column(String, nullable=False, unique=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    membership_id = Column(Integer, ForeignKey("memberships.id"))
    product_id = Column(Integer, ForeignKey("products.id"))
    credit_for_id = Column(Integer, ForeignKey("invoices.id"))
    description = Column(String, nullable=False)
    total_cents = Column(Integer, nullable=False)
    vat_rate = Column(Integer, nullable=False)
    invoice_date = Column(Date, nullable=False)
    due_date = Column(Date, nullable=False)
    status = Column(String, nullable=False, default="OPEN")  # OPEN, PENDING, PAID, FAILED, CREDITED
    method = Column(String)
    paid_at = Column(DateTime)
    # Aankoop in de app: product pas leveren zodra er betaald is.
    deliver_on_paid = Column(Boolean, nullable=False, default=False)
    mollie_payment_id = Column(String)
    attempts = Column(Integer, nullable=False, default=0)
    error = Column(String)
    customer = relationship("Customer")
    product = relationship("Product")


class CheckIn(Base):
    __tablename__ = "checkins"
    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    at = Column(DateTime, nullable=False)
    allowed = Column(Boolean, nullable=False)
    reason = Column(String, nullable=False)
    customer = relationship("Customer")


class Exercise(Base):
    __tablename__ = "exercises"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    muscle_group = Column(String)
    video_url = Column(String)


class WorkoutPlan(Base):
    __tablename__ = "workout_plans"
    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"))  # leeg = sjabloon
    name = Column(String, nullable=False)
    notes = Column(Text)
    items = Column(JSON, nullable=False)  # [{exercise_id, sets, reps, kg, note}]
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False)


class WorkoutLog(Base):
    __tablename__ = "workout_logs"
    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    plan_id = Column(Integer, ForeignKey("workout_plans.id"))
    date = Column(Date, nullable=False)
    note = Column(Text)
    entries = Column(JSON, nullable=False)  # [{exercise_id, sets: [{reps, kg}]}]
    customer = relationship("Customer")
    plan = relationship("WorkoutPlan")


class Measurement(Base):
    __tablename__ = "measurements"
    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    date = Column(Date, nullable=False)
    weight_kg = Column(Float)
    fat_pct = Column(Float)
    waist_cm = Column(Float)


class Message(Base):
    """Bericht aan een lid: altijd zichtbaar in de app, en per e-mail als SMTP is ingesteld."""

    __tablename__ = "messages"
    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"), nullable=False)
    kind = Column(String, nullable=False)
    subject = Column(String, nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False)
    status = Column(String, nullable=False, default="QUEUED")  # QUEUED, SENT, FAILED, APP_ONLY
    dedupe_key = Column(String, unique=True)
    customer = relationship("Customer")
