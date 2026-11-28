"""Background delivery for submitted orders.

The customer's submit request returns as soon as the order is saved.
Everything slow happens here: rendering and sending the admin and client
emails, and the Brevo CRM sync.

ORDER_NOTIFY_MODE:
  thread  (default) daemon thread in the web process. No extra infrastructure.
  celery  Celery task. Requires a worker with CELERY_BROKER_URL set.
ORDERS_SYNC_EMAIL=true runs everything inline (tests and debugging).

Safety net: services.sweep_abandoned_orders() re-sends any admin or client
email that did not go out (admin_notified / confirmation_sent flags).
"""
import logging
import threading

from django.conf import settings
from django.db import connection

from . import emails
from .models import Order

logger = logging.getLogger("orders")


def deliver_submitted(pk):
    """Send whatever has not been sent yet. Safe to run more than once."""
    order = Order.objects.select_related("visitor").filter(pk=pk).first()
    if order is None:
        logger.warning("Submitted order %s no longer exists; nothing to deliver", pk)
        return
    if not order.admin_notified:
        try:
            emails.send_admin_email(order, "submitted")
        except Exception:
            logger.exception("Admin email failed for %s", order.reference)
    if order.email and not order.confirmation_sent:
        try:
            emails.send_client_received_email(order)
        except Exception:
            logger.exception("Client confirmation failed for %s", order.reference)
    emails._sync_brevo(order)


def _thread_target(pk):
    try:
        deliver_submitted(pk)
    except Exception:
        logger.exception("Background delivery failed for order %s", pk)
    finally:
        connection.close()


def dispatch_submitted(pk):
    """Called once per order, after the submit transaction commits."""
    if getattr(settings, "ORDERS_SYNC_EMAIL", False):
        deliver_submitted(pk)
        return
    if getattr(settings, "ORDER_NOTIFY_MODE", "thread") == "celery":
        try:
            from .tasks import notify_submitted_task
            notify_submitted_task.apply_async((pk,), retry=False)
            return
        except Exception:
            logger.exception("Celery unavailable; delivering order %s in a thread", pk)
    threading.Thread(target=_thread_target, args=(pk,), daemon=True,
                     name=f"order-notify-{pk}").start()
