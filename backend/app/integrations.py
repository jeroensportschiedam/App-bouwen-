"""Koppelingen: Mollie (betalingen en incasso) en SMTP (e-mail). Beide optioneel."""
import logging
import os
import smtplib
from email.message import EmailMessage

import httpx

from . import models as m
from . import services as svc
from .errors import RuleError

log = logging.getLogger("ledenbeheer")
MOLLIE_URL = "https://api.mollie.com/v2"


def public_url() -> str:
    return os.environ.get("PUBLIC_URL", "http://localhost:8000").rstrip("/")


def mollie_enabled() -> bool:
    return bool(os.environ.get("MOLLIE_API_KEY"))


def _mollie(method: str, path: str, body=None, key=None) -> dict:
    headers = {"Authorization": f"Bearer {os.environ['MOLLIE_API_KEY']}"}
    if key:
        headers["Idempotency-Key"] = key
    try:
        r = httpx.request(method, MOLLIE_URL + path, json=body, headers=headers, timeout=15)
    except httpx.HTTPError as exc:
        raise RuleError("Mollie is niet bereikbaar. Probeer het later opnieuw.") from exc
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", "")
        except ValueError:
            detail = ""
        raise RuleError(f"Mollie weigert de betaling: {detail or r.status_code}")
    return r.json()


def create_payment(db, invoice, recurring=False):
    """Betaallink voor het lid, of (recurring) een automatische incasso op een bestaand mandaat.
    De eerste betaling van een abonnement legt het incassomandaat vast."""
    if not mollie_enabled():
        raise RuleError("Online betalen is nog niet ingesteld (Mollie).")
    with svc.LOCK:
        db.refresh(invoice)
        if invoice.credit_for_id or invoice.status not in ("OPEN", "FAILED"):
            raise RuleError("Voor deze factuur loopt al een betaling, of hij is al afgehandeld.")
        customer = invoice.customer
        body = {
            "amount": {"currency": "EUR", "value": f"{invoice.total_cents / 100:.2f}"},
            "description": f"Factuur {invoice.number}",
            "webhookUrl": f"{public_url()}/api/public/mollie-webhook",
            "metadata": {"invoice_id": invoice.id},
        }
        is_membership = invoice.membership_id or (invoice.product and invoice.product.kind == "MEMBERSHIP")
        if recurring:
            if not customer.mollie_mandate_id:
                raise RuleError("Dit lid heeft nog geen incassomachtiging.")
            body |= {"sequenceType": "recurring", "customerId": customer.mollie_customer_id,
                     "mandateId": customer.mollie_mandate_id}
        else:
            body["redirectUrl"] = f"{public_url()}/app#facturen"
            if is_membership:
                if not customer.mollie_customer_id:
                    made = _mollie("POST", "/customers", {"name": customer.name, "email": customer.email})
                    customer.mollie_customer_id = made["id"]
                    db.commit()
                body |= {"sequenceType": "first", "customerId": customer.mollie_customer_id}
        payment = _mollie("POST", "/payments", body, key=f"factuur-{invoice.id}-{invoice.attempts + 1}")
        invoice.attempts += 1
        invoice.mollie_payment_id, invoice.error = payment["id"], None
        if recurring:
            invoice.status = "PENDING"
        db.commit()
        return payment.get("_links", {}).get("checkout", {}).get("href")


def handle_webhook(db, payment_id: str):
    """Mollie stuurt alleen een id; de status halen we zelf op, dus de aanroep is niet te vervalsen."""
    payment = _mollie("GET", f"/payments/{payment_id}")
    invoice = db.get(m.Invoice, (payment.get("metadata") or {}).get("invoice_id") or 0)
    if invoice is None:
        return
    with svc.LOCK:
        db.refresh(invoice)
        status = payment["status"]
        charged_back = float((payment.get("amountChargedBack") or {}).get("value", 0)) > 0
        if charged_back:
            if invoice.status == "PAID" and invoice.mollie_payment_id == payment_id:
                svc.mark_failed(db, invoice.id, "Gestorneerd door het lid")
        elif status == "paid":
            if payment.get("mandateId"):
                invoice.customer.mollie_mandate_id = payment["mandateId"]
            if invoice.status in ("PAID", "CREDITED"):
                if invoice.mollie_payment_id != payment_id:
                    invoice.error = f"Dubbele betaling ontvangen ({payment_id}); controleer in Mollie"
                db.commit()
            else:
                invoice.mollie_payment_id = payment_id
                svc.mark_paid(db, invoice.id, payment.get("method") or "mollie")
        elif status in ("failed", "canceled", "expired") and invoice.mollie_payment_id == payment_id:
            if invoice.status == "PENDING":
                reason = (payment.get("details") or {}).get("bankReason")
                svc.mark_failed(db, invoice.id, reason or "Incasso mislukt")
        elif status == "pending" and invoice.status in ("OPEN", "FAILED"):
            invoice.status = "PENDING"
            db.commit()


def collect_due(db) -> int:
    """Incasseert nieuwe abonnementsfacturen van leden met een machtiging. Mislukte
    incasso's worden niet vanzelf herhaald; dat doet een medewerker bewust."""
    if not mollie_enabled():
        return 0
    done = 0
    rows = db.query(m.Invoice).join(m.Customer).filter(
        m.Invoice.status == "OPEN", m.Invoice.membership_id.isnot(None), m.Invoice.credit_for_id.is_(None),
        m.Invoice.attempts == 0, m.Customer.mollie_mandate_id.isnot(None)).all()
    for invoice in rows:
        try:
            create_payment(db, invoice, recurring=True)
            done += 1
        except RuleError as exc:
            invoice.error = str(exc)
            db.commit()
            log.warning("Incasso factuur %s niet gestart: %s", invoice.number, exc)
    return done


def smtp_enabled() -> bool:
    return bool(os.environ.get("SMTP_HOST") and os.environ.get("SMTP_FROM"))


def send_mail(to: str, subject: str, body: str):
    mail = EmailMessage()
    mail["From"], mail["To"], mail["Subject"] = os.environ["SMTP_FROM"], to, " ".join(subject.split())
    mail.set_content(body)
    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", "587")), timeout=20) as server:
        server.starttls()
        if os.environ.get("SMTP_USER"):
            server.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
        server.send_message(mail)


def deliver_messages(db):
    name = svc.settings(db)["studio_name"]
    for msg in db.query(m.Message).filter_by(status="QUEUED").order_by(m.Message.id).limit(100).all():
        if not smtp_enabled() or not msg.customer.email:
            msg.status = "APP_ONLY"
        else:
            try:
                send_mail(msg.customer.email, msg.subject, f"Hoi {msg.customer.name},\n\n{msg.body}\n\nGroet,\n{name}")
                msg.status = "SENT"
            except (OSError, smtplib.SMTPException) as exc:
                msg.status = "FAILED"
                log.warning("E-mail %s niet verzonden: %s", msg.id, exc)
        db.commit()
