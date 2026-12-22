"""Eerste installatie.

    python scripts/setup.py            maakt het eigenaarsaccount aan
    python scripts/setup.py --demo     vult een lege database met voorbeeldgegevens
"""
import getpass
import os
import random
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import models as m  # noqa: E402
from app import services as svc  # noqa: E402
from app.auth import hash_password  # noqa: E402
from app.clock import local_date, to_local, utcnow  # noqa: E402
from app.database import SessionLocal, init_db  # noqa: E402
from app.errors import CreditPoolError  # noqa: E402

DEMO_PASSWORD = "demo-wachtwoord"

EXERCISES = [("Back squat", "Benen"), ("Deadlift", "Rug/benen"), ("Bankdrukken", "Borst"), ("Overhead press", "Schouders"),
             ("Barbell row", "Rug"), ("Pull-up", "Rug"), ("Push-up", "Borst"), ("Lunge", "Benen"), ("Hip thrust", "Billen"),
             ("Leg press", "Benen"), ("Lat pulldown", "Rug"), ("Dumbbell curl", "Armen"), ("Triceps pushdown", "Armen"),
             ("Plank (sec)", "Core"), ("Kettlebell swing", "Full body"), ("Roeien (m)", "Conditie")]


def add_owner(db, name, email, password):
    trainer = m.Trainer(name=name)
    db.add(trainer)
    db.flush()
    db.add(m.User(email=email.strip().lower(), role="OWNER", trainer_id=trainer.id, password_hash=hash_password(password)))
    if not db.query(m.Exercise).first():
        db.add_all(m.Exercise(name=n, muscle_group=g) for n, g in EXERCISES)
    db.commit()
    return trainer


def demo(db):
    rnd, now = random.Random(7), utcnow()
    today = local_date(now)
    db.merge(m.Setting(key="studio_name", value="Demo Studio"))
    eva = add_owner(db, "Eva Eigenaar", "eigenaar@example.test", DEMO_PASSWORD)
    tom = m.Trainer(name="Tom Trainer")
    db.add(tom)
    db.flush()
    db.add(m.User(email="trainer@example.test", role="TRAINER", trainer_id=tom.id, password_hash=hash_password(DEMO_PASSWORD)))
    zaal = m.Location(name="Grote zaal")
    club, pt = m.SessionType.CLUB, m.SessionType.PT
    acts = [m.Activity(name="Clubtraining Basis", session_type=club, color="#1f6f5c", capacity=8, min_participants=3,
                       description="Kracht en conditie voor elk niveau."),
            m.Activity(name="Clubtraining Groei", session_type=club, color="#b4552d", capacity=6, min_participants=3,
                       description="Voor wie een stap verder wil."),
            m.Activity(name="Personal training", session_type=pt, color="#4a5aa8", capacity=1, trial_allowed=False,
                       description="Een-op-een met je trainer.")]
    P = m.Product
    prods = [P(name="Club Basis", kind="MEMBERSHIP", price_cents=4950, club_credits=4, min_term_months=3,
               description="4 clubtrainingen per maand."),
             P(name="Club Onbeperkt", kind="MEMBERSHIP", price_cents=7900, club_credits=-1, description="Zo vaak als je wilt."),
             P(name="Club + PT", kind="MEMBERSHIP", price_cents=19900, club_credits=4, pt_credits=4, interval="FOUR_WEEKS",
               description="4 clubtrainingen en 4 PT-sessies per 4 weken."),
             P(name="10-rittenkaart Club", kind="PACK", price_cents=13500, club_credits=10, validity_days=180),
             P(name="5-rittenkaart PT", kind="PACK", price_cents=29500, pt_credits=5, validity_days=120)]
    db.add_all([zaal, *acts, *prods])
    db.flush()
    start = today - timedelta(days=28)
    for wd, t, a, tr in [(0, "09:00", 0, eva), (0, "19:00", 1, tom), (1, "18:30", 0, tom), (2, "09:00", 0, eva), (2, "19:30", 1, tom),
                         (3, "18:30", 0, eva), (4, "07:00", 1, tom), (5, "10:00", 0, eva), (1, "11:00", 2, eva), (3, "14:00", 2, tom)]:
        db.add(m.Series(activity_id=acts[a].id, trainer_id=tr.id, location_id=zaal.id, weekday=wd, time=t, duration_min=60,
                        capacity=acts[a].capacity, start_date=start))
    db.commit()
    svc.generate_series(db, today=start)
    for sr in db.query(m.Series):
        sr.generated_until = start + timedelta(days=svc.GENERATE_DAYS)
    db.commit()
    svc.generate_series(db)

    names = ["Sanne de Vries", "Daan Bakker", "Fatima El Amrani", "Lars Visser", "Noor Jansen", "Emre Yilmaz", "Julia Smit",
             "Bram Mulder", "Lotte de Boer", "Sem Peters", "Mila Hendriks", "Tim van Dijk", "Yara Bos", "Ruben Vos"]
    people = []
    for i, n in enumerate(names):
        c = m.Customer(name=n, email=f"lid{i + 1}@example.test", phone="06 0000 0000", membership_type=club, city="Schiedam",
                       customer_since=start, status=m.CustomerStatus.ACTIVE, marketing_opt_in=i % 2 == 0,
                       tags="ochtend" if i % 4 == 0 else None)
        db.add(c)
        people.append(c)
    db.commit()
    for i, c in enumerate(people[:12]):
        ms = svc.start_membership(db, customer_id=c.id, product_id=prods[(1, 0, 2)[i % 3]].id, start=start + timedelta(days=i % 5),
                                  today=start + timedelta(days=5))
        svc._add_credits(db, c.id, club, 4, now + timedelta(days=20), ms.id)
    svc.sell(db, customer_id=people[12].id, product_id=prods[3].id)
    db.commit()
    svc.run_billing(db)
    for i, inv in enumerate(db.query(m.Invoice).order_by(m.Invoice.id).all()):
        if i == 3:
            svc.mark_failed(db, inv.id, "Onvoldoende saldo")
        elif i % 6 != 5:
            svc.mark_paid(db, inv.id, rnd.choice(["pin", "overboeking"]))
            inv.paid_at = min(now, now - timedelta(days=(today - inv.invoice_date).days - 1))
    db.commit()

    done = (m.BookingStatus.COMPLETED, m.BookingStatus.COMPLETED, m.BookingStatus.COMPLETED, m.BookingStatus.NO_SHOW)
    for s in db.query(m.Session).filter(m.Session.session_type == club, m.Session.start_time < now + timedelta(days=6)) \
            .order_by(m.Session.start_time).all():
        past = s.end_time < now
        for c in rnd.sample(people[:10], rnd.randint(2, 5)):
            if past:  # historie rechtstreeks; boeken in het verleden kan niet via de regels
                credit = m.Credit(customer_id=c.id, session_type=club, status=m.CreditStatus.USED, source=m.CreditSource.GRANT,
                                  granted_at=s.start_time, expires_at=s.end_time)
                db.add(credit)
                db.flush()
                db.add(m.Booking(customer_id=c.id, session_id=s.id, credit_id=credit.id, status=rnd.choice(done),
                                 booked_at=s.start_time - timedelta(days=2)))
                db.commit()
            else:
                try:
                    svc.book(db, customer_id=c.id, session_id=s.id)
                except CreditPoolError:
                    db.rollback()
    lead_session = db.query(m.Session).filter(m.Session.activity_id == acts[0].id, m.Session.start_time > now).first()
    svc.request_trial(db, name="Proeflid Kim", email="kim@example.test", phone="06 0000 0000", session_id=lead_session.id,
                      marketing_opt_in=True)

    sanne, ex = people[0], {e.name: e.id for e in db.query(m.Exercise)}
    db.add(m.User(email=sanne.email, role="MEMBER", customer_id=sanne.id, password_hash=hash_password(DEMO_PASSWORD)))
    items = [{"exercise_id": ex["Back squat"], "sets": 3, "reps": "8", "kg": 50, "note": "Rustig zakken"},
             {"exercise_id": ex["Bankdrukken"], "sets": 3, "reps": "8", "kg": 35, "note": None}]
    plan = m.WorkoutPlan(name="Full body A", customer_id=sanne.id, items=items, created_at=now, notes="Twee keer per week.")
    db.add_all([plan, m.WorkoutPlan(name="Startersschema", items=items, created_at=now)])
    db.flush()
    for i, (sq, bp) in enumerate([(42.5, 30), (45, 30), (47.5, 32.5), (47.5, 35), (52.5, 35)]):
        d = to_local(now).date() - timedelta(days=26 - 6 * i)
        db.add(m.WorkoutLog(customer_id=sanne.id, plan_id=plan.id, date=d, entries=[
            {"exercise_id": ex["Back squat"], "sets": [{"reps": 8, "kg": sq}] * 3},
            {"exercise_id": ex["Bankdrukken"], "sets": [{"reps": 8, "kg": bp}] * 3}]))
        db.add(m.Measurement(customer_id=sanne.id, date=d, weight_kg=71 - 0.3 * i))
    db.commit()
    print(f"Demo klaar. Wachtwoord voor alle accounts: {DEMO_PASSWORD}\n  eigenaar@example.test (beheer)\n"
          "  trainer@example.test (beheer, beperkt)\n  lid1@example.test (ledenapp)")


def main():
    init_db()
    db = SessionLocal()
    if "--demo" in sys.argv:
        if db.query(m.Customer).first() or db.query(m.User).first():
            sys.exit("De database bevat al gegevens. Gebruik een lege database voor de demo.")
        return demo(db)
    name, email = input("Je naam: ").strip(), input("Je e-mailadres: ").strip().lower()
    if not name or "@" not in email or db.query(m.User).filter_by(email=email).first():
        sys.exit("Naam of e-mailadres is ongeldig of bestaat al.")
    password = getpass.getpass("Wachtwoord (minstens 10 tekens): ")
    if len(password) < 10 or password != getpass.getpass("Herhaal wachtwoord: "):
        sys.exit("Wachtwoord te kort of niet gelijk.")
    add_owner(db, name, email, password)
    print("Eigenaarsaccount aangemaakt. Log in op /login.")


if __name__ == "__main__":
    main()
