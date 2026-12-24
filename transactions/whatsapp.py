import logging
import re
import threading
import time
import random

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

# All African country/territory calling codes (North, East, Horn, Central, Southern, West)
SUPPORTED_COUNTRY_CODES = (
    # North Africa
    "213", "20", "218", "212", "211", "249", "216",
    # East Africa
    "257", "269", "254", "261", "265", "230", "262", "258", "250", "248", "255", "256",
    # Horn of Africa
    "253", "291", "251", "252",
    # Central Africa
    "244", "237", "236", "235", "243", "242", "240", "241", "239",
    # Southern Africa
    "267", "266", "264", "27", "268", "260", "263",
    # West Africa & Atlantic territories
    "247", "229", "226", "238", "225", "220", "233", "224", "245", "231",
    "223", "222", "227", "234", "290", "221", "232", "228",
)


def _get_base_url() -> str:
    return getattr(settings, "SITE_URL", "https://aluspotlight.com").rstrip("/")

def human_delay(min_seconds: float = 3.0, max_seconds: float = 7.0) -> None:
    """Pause for a randomized interval to avoid uniform burst timing."""
    time.sleep(random.uniform(min_seconds, max_seconds))

def _get_my_orders_url() -> str:
    return getattr(settings, "MY_ORDERS_URL", f"{_get_base_url()}/my-orders/")


def _get_support_url() -> str:
    return getattr(settings, "SUPPORT_URL", f"{_get_base_url()}/support/")


def format_whatsapp_number(phone: str, default_country_code: str = "230") -> str:
    """
    Normalize local and international African phone numbers to digits-only format for WAHA.
    Handles:
      - +250 78... / 0025078... -> 25078...
      - +234 080... / 0023480... -> 23480...
      - +27 082...  / 002782...  -> 2782...
      - 5xxxxxxx    / 5712 3456  -> 2305xxxxxxx (local Mauritius default)
    """
    if not phone:
        return ""

    raw = phone.strip()
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return ""

    # 1. Explicitly international: starts with "+"
    if raw.startswith("+"):
        for cc in SUPPORTED_COUNTRY_CODES:
            if digits.startswith(f"{cc}0"):
                return f"{cc}{digits[len(cc) + 1:]}"
        return digits

    # 2. Explicitly international: starts with "00"
    if digits.startswith("00"):
        stripped = digits[2:]
        for cc in SUPPORTED_COUNTRY_CODES:
            if stripped.startswith(f"{cc}0"):
                return f"{cc}{stripped[len(cc) + 1:]}"
        return stripped

    # 3. Already includes a known African country code without "+" or "00"
    if len(digits) >= 10 and digits.startswith(SUPPORTED_COUNTRY_CODES):
        for cc in SUPPORTED_COUNTRY_CODES:
            if digits.startswith(f"{cc}0"):
                return f"{cc}{digits[len(cc) + 1:]}"
        return digits

    # 4. Local Mauritius number (8 digits, e.g. 5xxxxxxx)
    if len(digits) == 8:
        return f"{default_country_code}{digits}"

    # 5. Fallback for any other valid international length (10–15 digits)
    if 10 <= len(digits) <= 15:
        return digits

    # Return empty so send_whatsapp_message skips and triggers email fallback
    return ""


def resolve_chat_id(number: str, api_url: str, headers: dict, session: str) -> str:
    """Ask WAHA for the contact's @lid first; fall back to @c.us."""
    try:
        resp = requests.get(
            f"{api_url}/api/{session}/lids/pn/{number}",
            headers=headers,
            timeout=5,
        )
        if resp.ok:
            lid = resp.json().get("lid")
            if lid:
                logger.info("WAHA resolved %s -> %s", number, lid)
                return lid
    except requests.RequestException as exc:
        logger.debug("WAHA lid lookup skipped for %s: %s", number, exc)
    return f"{number}@c.us"


def send_whatsapp_message(phone: str, text: str, timeout: int = 8) -> bool:
    """Send a plain text message via local WAHA. Returns True on success."""
    number = format_whatsapp_number(phone)
    api_key = getattr(settings, "WHATSAPP_API_KEY", "")
    api_url = getattr(settings, "WHATSAPP_API_URL", "http://127.0.0.1:3000").rstrip("/")
    session = getattr(settings, "WHATSAPP_SESSION", "default")

    if not number or not api_key:
        logger.warning(
            "WAHA skipped: missing/invalid phone (%r) or WHATSAPP_API_KEY.",
            phone,
        )
        return False

    headers = {
        "Content-Type": "application/json",
        "X-Api-Key": api_key,
    }
    chat_id = resolve_chat_id(number, api_url, headers, session)
    payload = {
        "session": session,
        "chatId": chat_id,
        "text": text,
    }

    try:
        resp = requests.post(
            f"{api_url}/api/sendText",
            json=payload,
            headers=headers,
            timeout=timeout,
        )
        if not resp.ok:
            logger.warning(
                "WAHA %s for %s (%s): %s",
                resp.status_code,
                number,
                chat_id,
                resp.text,
            )
            return False
        logger.info("WAHA sent message to %s (%s)", number, chat_id)
        return True
    except requests.RequestException as exc:
        logger.warning("WAHA send failed for %s (%s): %s", number, chat_id, exc)
        return False


def build_vendor_order_whatsapp(order, portal_message: str) -> str:
    """Format the vendor order alert with a required reply prompt and support link."""
    support_url = _get_support_url()
    return (
        f"🛍️ *New Order Received — {order.store.name}*\n\n"
        f"{portal_message}\n\n"
        f"Need help with this order? Contact support: {support_url}\n\n"
        f"━━━━━━━━━━━━━━\n"
        f"⚠️ *Action Required:* Save this number if you haven't saved it.\n"
        f"⚠️ *Action Required:* Please *reply \"CONFIRM\"* to acknowledge this order "
        f"(or reply with any question/issue about stock or pickup time)."
    )


def build_customer_order_whatsapp(customer_name: str, order, store) -> str:
    """Format the customer order confirmation with tracking/support links and reply prompt."""
    items_lines = "\n".join(
        f"• {i.quantity}× {i.product_name}"
        f"{f' ({i.variant_name})' if i.variant_name else ''}"
        f" — MUR {i.line_total}"
        for i in order.items.all()
    )
    location_info = (
        f"Delivery to: {order.delivery_address}"
        if order.fulfilment_method == order.Fulfilment.DELIVERY
        else f"Pickup at: {order.pickup_location or store.pickup_location or 'Campus / Store default'}"
    )
    my_orders_url = _get_my_orders_url()
    support_url = _get_support_url()

    return (
        f"Hi {customer_name} 👋\n"
        f"Your order *{order.order_number}* with *{store.name}* has been placed!\n\n"
        f"{items_lines}\n\n"
        f"Fulfilment: {order.get_fulfilment_method_display()} ({location_info})\n"
        f"Payment: {order.get_payment_method_display()}\n"
        f"*Total: MUR {order.total}*\n\n"
        f"📦 *Track your order:* {my_orders_url}\n"
        f"🆘 *Having an issue?* {support_url}\n\n"
        f"━━━━━━━━━━━━━━\n"
        f"⚠️ *Action Required:* Save this number if you haven't saved it.\n"
        f"⚠️ *Please reply \"YES\"* to confirm your order and keep updates active."
    )


def send_order_whatsapp_with_email_fallback(
    customer_user,
    customer_name: str,
    created_orders: list,
    email_fallback_fn,
    delay_seconds: float = 3.0,
) -> None:
    """
    Sends vendor WhatsApp -> waits `delay_seconds` -> sends customer WhatsApp.
    Falls back to `email_fallback_fn` for any order where either send fails.
    """
    failed_orders = []

    for store, order, portal_message in created_orders:
        vendor_phone = getattr(store, "contact_phone", "") or getattr(store.owner, "phone", "")
        customer_phone = order.customer_phone

        # 1. Send to Vendor
        vendor_msg = build_vendor_order_whatsapp(order, portal_message)
        vendor_ok = send_whatsapp_message(vendor_phone, vendor_msg)

        # 2. Delay before sending to Customer (reduces burst/ban risk)
        human_delay(3.5, 8.5)

        # 3. Send to Customer
        customer_msg = build_customer_order_whatsapp(customer_name, order, store)
        customer_ok = send_whatsapp_message(customer_phone, customer_msg)

        # 4. If either WhatsApp failed, queue this order for email fallback
        if not (vendor_ok and customer_ok):
            failed_orders.append((store, order, portal_message))

    if failed_orders:
        logger.info("Falling back to email for %d order(s).", len(failed_orders))
        email_fallback_fn(customer_user, customer_name, failed_orders)


def dispatch_order_notifications_async(
    customer_user,
    customer_name: str,
    created_orders: list,
    email_fallback_fn,
    delay_seconds: float = 3.0,
) -> None:
    """Run WhatsApp + email fallback in a daemon thread so Gunicorn stays unblocked."""
    thread = threading.Thread(
        target=send_order_whatsapp_with_email_fallback,
        args=(customer_user, customer_name, created_orders, email_fallback_fn, delay_seconds),
        daemon=True,
    )
    thread.start()
    

def _get_my_bookings_url() -> str:
    return getattr(settings, "MY_BOOKINGS_URL", f"{_get_base_url()}/my-bookings/")


def build_vendor_booking_whatsapp(booking, portal_message: str) -> str:
    """Format the provider booking alert with a required reply prompt and support link."""
    support_url = _get_support_url()
    return (
        f"📅 *New Booking Request — {booking.service.store.name}*\n\n"
        f"{portal_message}\n\n"
        f"Need help with this booking? Contact support: {support_url}\n\n"
        f"━━━━━━━━━━━━━━\n"
        f"⚠️ *Action Required:* Save this number if you haven't saved it.\n"
        f"⚠️ *Action Required:* Please *reply \"CONFIRM\"* to acknowledge this booking "
        f"(or reply if you need to reschedule)."
    )


def build_customer_booking_whatsapp(customer_name: str, booking) -> str:
    """Format the customer booking confirmation with tracking/support links and reply prompt."""
    service = booking.service
    store = service.store
    my_bookings_url = _get_my_bookings_url()
    support_url = _get_support_url()

    return (
        f"Hi {customer_name} 👋\n"
        f"Your booking request *{booking.reference}* with *{store.name}* has been submitted!\n\n"
        f"• Service: {service.name}\n"
        f"• Date & Time: {booking.start_at:%a, %d %b %Y, %H:%M}\n"
        f"• People: {booking.seats}\n"
        f"*Estimated Total: MUR {booking.total_price}*\n\n"
        f"📅 *Track your booking:* {my_bookings_url}\n"
        f"🆘 *Having an issue?* {support_url}\n\n"
        f"━━━━━━━━━━━━━━\n"
        f"⚠️ *Action Required:* Save this number if you haven't saved it.\n"
        f"⚠️ *Please reply \"YES\"* to confirm your booking and keep updates active."
    )


def send_booking_whatsapp_with_email_fallback(
    customer_name: str,
    booking,
    portal_message: str,
    email_fallback_fn,
) -> None:
    """
    Sends vendor WhatsApp -> waits `delay_seconds` -> sends customer WhatsApp.
    Falls back to `email_fallback_fn` if either send fails.
    """
    store = booking.service.store
    vendor_phone = getattr(store, "contact_phone", "") or getattr(store.owner, "phone", "")
    customer_phone = booking.customer_phone

    # 1. Send to Provider / Vendor
    vendor_msg = build_vendor_booking_whatsapp(booking, portal_message)
    vendor_ok = send_whatsapp_message(vendor_phone, vendor_msg)

    # 2. Delay before sending to Customer (reduces burst/ban risk)
    human_delay(3.5, 8.5)

    # 3. Send to Customer
    customer_msg = build_customer_booking_whatsapp(customer_name, booking)
    customer_ok = send_whatsapp_message(customer_phone, customer_msg)

    # 4. If either WhatsApp failed, fall back to email
    if not (vendor_ok and customer_ok):
        logger.info("Falling back to email for booking %s.", booking.reference)
        email_fallback_fn(booking)


def dispatch_booking_notifications_async(
    customer_name: str,
    booking,
    portal_message: str,
    email_fallback_fn,
    delay_seconds: float = 3.0,
) -> None:
    """Run booking WhatsApp + email fallback in a daemon thread so Gunicorn stays unblocked."""
    thread = threading.Thread(
        target=send_booking_whatsapp_with_email_fallback,
        args=(customer_name, booking, portal_message, email_fallback_fn, delay_seconds),
        daemon=True,
    )
    thread.start()