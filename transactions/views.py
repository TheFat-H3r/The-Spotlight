from collections import defaultdict
from decimal import Decimal
import logging
import json
import uuid

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.mail import send_mail
from django.core.exceptions import ValidationError
from urllib.parse import quote
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import strip_tags
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.db.models import F
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST, require_http_methods
from accounts.models import User
from stores.models import Product, Service, Store
from transactions.whatsapp import dispatch_booking_notifications_async, dispatch_order_notifications_async
from .models import AvailabilitySlot, Booking, Cart, CartItem, Order, OrderItem, OrderStatusHistory, VendorNotification

logger = logging.getLogger(__name__)


# ==========================================
# 1. CUSTOMER VIEWS (Placing & Viewing History)
# ==========================================
@login_required
def cart_detail(request):
    cart, _ = Cart.objects.get_or_create(customer=request.user)
    items = list(
        cart.items.select_related("product", "product__store").all() # type: ignore
    )

    # Group items by store so the customer sees how their cart splits per vendor
    grouped_by_store = defaultdict(lambda: {"items": [], "subtotal": Decimal("0.00")})
    for item in items:
        store = item.product.store
        grouped_by_store[store]["items"].append(item)
        grouped_by_store[store]["subtotal"] += item.line_total

    context = {
        "cart": cart,
        "items": items,
        "grouped_stores": dict(grouped_by_store),
    }
    return render(request, "transactions/cart_detail.html", context)


@login_required
def checkout(request):
    cart = get_object_or_404(Cart, customer=request.user)
    cart_items = list(
        cart.items.select_related("product", "product__store", "product__store__owner")  # type: ignore
    )
    store = cart_items[0].product.store if cart_items else None  # type: ignore

    if not cart_items:
        messages.warning(request, "Your cart is empty.")
        return redirect("transactions:cart_detail")

    # Pre-fill contact & campus residence details
    default_phone = getattr(request.user, "phone", "") or ""
    residence = getattr(request.user, "residence", "") or ""
    room_number = getattr(request.user, "room_number", "") or ""

    delivery_location = f"{residence} {room_number}".strip()
    pickup_location = getattr(store, "pickup_location", "") if store else ""

    # Group items by store for display and per-store order creation
    items_by_store = defaultdict(list)
    for item in cart_items:
        items_by_store[item.product.store].append(item)

    if request.method == "POST":
        customer_name = (
            request.POST.get("customer_name", "").strip()
            or request.user.get_full_name()
            or request.user.email
        )
        customer_phone = request.POST.get("customer_phone", "").strip()
        fulfilment_method = request.POST.get(
            "fulfilment_method", Order.Fulfilment.PICKUP
        )
        pickup_location = request.POST.get("pickup_location", "").strip()
        delivery_address = request.POST.get("delivery_address", "").strip()
        payment_method = request.POST.get(
            "payment_method", Order.PaymentMethod.CASH
        )
        customer_note = request.POST.get("customer_note", "").strip()

        # Validate choice values against TextChoices
        if fulfilment_method not in Order.Fulfilment.values:
            fulfilment_method = Order.Fulfilment.PICKUP
        if payment_method not in Order.PaymentMethod.values:
            payment_method = Order.PaymentMethod.CASH

        if not customer_phone:
            messages.error(
                request,
                "Please provide a phone or WhatsApp number so the store can contact you.",
            )
            return redirect("transactions:checkout")

        if fulfilment_method == Order.Fulfilment.DELIVERY and not delivery_address:
            messages.error(
                request,
                "Please enter a delivery address or campus hall/room.",
            )
            return redirect("transactions:checkout")

        shared_checkout_ref = uuid.uuid4()
        created_orders = []

        try:
            with transaction.atomic():
                # Lock all involved products to prevent overselling
                product_ids = [item.product_id for item in cart_items]
                locked_products = {
                    p.pk: p
                    for p in Product.objects.select_for_update().filter(pk__in=product_ids)
                }

                # Verify stock before creating any orders
                for item in cart_items:
                    product = locked_products[item.product_id]
                    if hasattr(product, "stock") and product.stock is not None:
                        if product.stock < item.quantity:
                            raise ValidationError(
                                f"Sorry, only {product.stock} unit(s) of '{product.name}' remain in stock."
                            )

                # Create one Order per store sharing the same checkout_reference
                for order_store, store_items in items_by_store.items():
                    order = Order.objects.create(
                        checkout_reference=shared_checkout_ref,
                        customer=request.user,
                        store=order_store,
                        customer_name=customer_name,
                        customer_phone=customer_phone,
                        customer_email=request.user.email,
                        fulfilment_method=fulfilment_method,
                        pickup_location=pickup_location,
                        delivery_address=delivery_address,
                        payment_method=payment_method,
                        customer_note=customer_note,
                    )

                    OrderItem.objects.bulk_create([
                        OrderItem(
                            order=order,
                            product=item.product,
                            product_name=item.product.name,
                            variant_name=item.variant_name,
                            sku=getattr(item.product, "sku", ""),
                            unit_price=item.product.price,
                            quantity=item.quantity,
                        )
                        for item in store_items
                    ])

                    # Deduct stock so RELEASES_STOCK on cancel/reject stays balanced
                    for item in store_items:
                        if hasattr(locked_products[item.product_id], "stock"):
                            Product.objects.filter(pk=item.product_id).update(
                                stock=F("stock") - item.quantity
                            )

                    # Calculate and freeze subtotal & total
                    order.recalculate_totals()
                    order.save(update_fields=["subtotal", "total"])

                    # Log initial status in OrderStatusHistory
                    OrderStatusHistory.objects.create(
                        order=order,
                        from_status="",
                        to_status=Order.Status.PENDING,
                        changed_by=request.user,
                        note="Order placed by customer.",
                    )

                    # Create portal message for the store's dashboard
                    items_lines = "\n".join(
                        f"- {i.quantity} × {i.product.name}"
                        f"{f' ({i.variant_name})' if i.variant_name else ''}"
                        f" — MUR {i.line_total}"
                        for i in store_items
                    )
                    location_info = (
                        f"Delivery to: {delivery_address}"
                        if fulfilment_method == Order.Fulfilment.DELIVERY
                        else f"Pickup at: {pickup_location or 'Campus / Store default'}"
                    )
                    portal_message = (
                        f"New Order {order.order_number} from {customer_name}\n"
                        f"Phone/WhatsApp: {customer_phone}\n"
                        f"Email: {request.user.email}\n"
                        f"Fulfilment: {order.get_fulfilment_method_display()} ({location_info})\n"
                        f"Payment: {order.get_payment_method_display()}\n"
                        f"Customer Note: {customer_note or 'None'}\n\n"
                        f"Items:\n{items_lines}\n\n"
                        f"Order Total: MUR {order.total}\n"
                        f"Please contact the customer to confirm and coordinate."
                    )

                    VendorNotification.objects.create(
                        store=order_store,
                        order=order,
                        title=f"New Order {order.order_number} (MUR {order.total})",
                        message=portal_message,
                    )

                    created_orders.append((order_store, order, portal_message))

                # Clear the cart once all orders succeed
                cart.items.all().delete()  # type: ignore

                # Trigger WhatsApp (vendor -> 3s wait -> customer) with email fallback
                # strictly AFTER the DB transaction commits
                transaction.on_commit(
                    lambda: dispatch_order_notifications_async(
                        request.user,
                        customer_name,
                        created_orders,
                        email_fallback_fn=_send_order_notifications,
                        delay_seconds=3.0,
                    )
                )

        except ValidationError as exc:
            messages.error(request, exc.message)
            return redirect("transactions:cart_detail")

        return render(
            request,
            "transactions/checkout_success.html",
            {
                "orders": [order for _, order, _ in created_orders],
                "checkout_reference": shared_checkout_ref,
            },
        )

    context = {
        "cart": cart,
        "items": cart_items,
        "items_by_store": dict(items_by_store),
        "default_name": request.user.get_full_name() or "",
        "default_phone": default_phone,
        "delivery_location": delivery_location,
        "pickup_location": pickup_location,
        "fulfilment_choices": Order.Fulfilment.choices,
        "payment_choices": Order.PaymentMethod.choices,
    }
    return render(request, "transactions/checkout.html", context)


def _abs_url(base_url: str, path: str) -> str:
    if not path:
        return ""
    if path.startswith(("http://", "https://")):
        return path
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def _build_order_email_payload(store, order, base_url: str, support_email: str) -> dict:
    """Prepares absolute image URLs, action links, and item data for HTML email templates."""
    store_logo_url = ""
    if getattr(store, "logo", None):
        store_logo_url = _abs_url(base_url, store.logo.url)

    store_url = _abs_url(
        base_url, reverse("core:store_detail", kwargs={"slug": store.slug})
    )
    review_url = _abs_url(
        base_url, reverse("core:submit-review", kwargs={"slug": store.slug})
    )
    # Adjust 'accounts:user_profile' to your dedicated order-tracking URL if you add one later
    track_url = f"{_abs_url(base_url, reverse('accounts:user_profile'))}?ref={order.checkout_reference}"

    vendor_email = getattr(store, "email", None) or getattr(store.owner, "email", "")
    vendor_phone = getattr(store, "contact_phone", "")
    contact_subject = quote(f"Question about Order {order.order_number} on The Spotlight")
    contact_store_url = (
        f"mailto:{vendor_email}?subject={contact_subject}"
        if vendor_email
        else store_url
    )

    report_subject = quote(
        f"[Issue Report] Order {order.order_number} (Ref: {order.checkout_reference})"
    )
    report_url = f"mailto:{support_email}?subject={report_subject}"

    items_data = []
    for item in order.items.select_related("product").all():
        image_url = ""
        if item.product and getattr(item.product, "image", None):
            image_url = _abs_url(base_url, item.product.image.url)
        items_data.append(
            {
                "name": item.display_name,
                "quantity": item.quantity,
                "unit_price": item.unit_price,
                "line_total": item.line_total,
                "image_url": image_url,
            }
        )

    return {
        "store": store,
        "order": order,
        "store_logo_url": store_logo_url,
        "vendor_email": vendor_email,
        "vendor_phone": vendor_phone,
        "store_location": getattr(store, "location", "") or getattr(store, "address", ""),
        "store_url": store_url,
        "review_url": review_url,
        "track_url": track_url,
        "contact_store_url": contact_store_url,
        "report_url": report_url,
        "items": items_data,
    }


def _send_order_notifications(customer, customer_name, created_orders, request=None):
    sender = getattr(
        settings, "DEFAULT_FROM_EMAIL", "The Spotlight <e.mugisha7@alustudent.com>"
    )
    support_email = getattr(settings, "SUPPORT_EMAIL", "support@aluspotlight.com")
    base_url = (
        request.build_absolute_uri("/").rstrip("/")
        if request is not None
        else getattr(settings, "SITE_URL", "https://aluspotlight.com").rstrip("/")
    )

    enriched_orders = [
        _build_order_email_payload(store, order, base_url, support_email)
        for store, order, _ in created_orders
    ]

    # 1. Notify each seller/store via HTML + Plain Text email (includes full buyer details)
    for payload in enriched_orders:
        vendor_email = payload["vendor_email"]
        order = payload["order"]
        store = payload["store"]

        if vendor_email:
            html_body = render_to_string(
                "emails/vendor_new_order.html",
                {
                    **payload,
                    "buyer_name": customer_name,
                    "buyer_email": order.customer_email or customer.email,
                    "buyer_phone": order.customer_phone,
                    "support_email": support_email,
                },
            )
            text_body = strip_tags(html_body)

            msg = EmailMultiAlternatives(
                subject=f"[The Spotlight] New Order {order.order_number} — {store.name}",
                body=text_body,
                from_email=sender,
                to=[vendor_email],
                reply_to=[order.customer_email] if order.customer_email else None,
            )
            msg.attach_alternative(html_body, "text/html")
            msg.send(fail_silently=True)

    # 2. Send rich confirmation email to the customer
    if customer.email and enriched_orders:
        first_order = enriched_orders[0]["order"]
        checkout_ref = first_order.checkout_reference
        grand_total = sum(p["order"].total for p in enriched_orders)
        global_track_url = (
            f"{_abs_url(base_url, reverse('accounts:user_profile'))}?ref={checkout_ref}"
        )
        global_report_url = (
            f"mailto:{support_email}?subject="
            f"{quote(f'[Support Request] Checkout Ref {checkout_ref}')}"
        )

        html_body = render_to_string(
            "emails/customer_order_confirmation.html",
            {
                "customer_name": customer_name,
                "customer_email": customer.email,
                "checkout_reference": checkout_ref,
                "grand_total": grand_total,
                "orders_data": enriched_orders,
                "global_track_url": global_track_url,
                "global_report_url": global_report_url,
                "support_email": support_email,
            },
        )
        text_body = strip_tags(html_body)

        msg = EmailMultiAlternatives(
            subject=f"[The Spotlight] Order Confirmation — Ref #{str(checkout_ref)[:8].upper()}",
            body=text_body,
            from_email=sender,
            to=[customer.email],
        )
        msg.attach_alternative(html_body, "text/html")
        msg.send(fail_silently=True)

@login_required
@require_http_methods(["GET", "POST"])
def add_to_cart(request, product_id):
    product = get_object_or_404(Product, pk=product_id, is_available=True)

    # Read from request.POST if POST, otherwise fall back to request.GET
    data = request.POST if request.method == "POST" else request.GET

    # 1. Prevent store owners from adding their own products
    if getattr(product.store, "owner_id", None) == request.user.id:
        msg = "You cannot add your own store's product to your cart."
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"status": "error", "message": msg}, status=400)
        messages.warning(request, msg)
        return redirect("transactions:cart_detail")

    # 2. Check stock BEFORE creating Cart or CartItem
    has_stock_tracking = hasattr(product, "stock") and product.stock is not None
    if has_stock_tracking and product.stock <= 0: # type: ignore
        msg = f"{product.name} is currently out of stock."
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"status": "error", "message": msg}, status=400)
        messages.error(request, msg)
        return redirect("transactions:cart_detail")

    # 3. Parse quantity, variant_name, and optional JSON customizations
    try:
        quantity = max(1, int(data.get("quantity", 1)))
    except (ValueError, TypeError):
        quantity = 1

    variant_name = data.get("variant_name", "").strip()

    raw_options = data.get("selected_options", "")
    try:
        selected_options = json.loads(raw_options) if raw_options else {}
        if not isinstance(selected_options, dict):
            selected_options = {}
    except json.JSONDecodeError:
        selected_options = {}

    # 4. Add or increment inside an atomic transaction
    with transaction.atomic():
        cart, _ = Cart.objects.get_or_create(customer=request.user)

        cart_item, created = CartItem.objects.select_for_update().get_or_create(
            cart=cart,
            product=product,
            variant_name=variant_name,
            defaults={
                "quantity": quantity,
                "selected_options": selected_options,
            },
        )

        new_quantity = quantity if created else cart_item.quantity + quantity

        if has_stock_tracking and new_quantity > product.stock: # type: ignore
            new_quantity = product.stock
            messages.warning(
                request,
                f"Only {product.stock} unit(s) of {product.name} available; cart updated to max stock.",
            )

        if not created:
            cart_item.quantity = new_quantity
            if selected_options:
                cart_item.selected_options = selected_options
            cart_item.save(update_fields=["quantity", "selected_options"])
        elif new_quantity != quantity:
            cart_item.quantity = new_quantity
            cart_item.save(update_fields=["quantity"])

    success_msg = f"Added {new_quantity} × {product.name} to your cart."

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse(
            {
                "status": "ok",
                "message": success_msg,
                "cart_total_items": cart.total_items,
                "cart_subtotal": str(cart.subtotal),
            }
        )

    messages.success(request, success_msg)
    return redirect("transactions:cart_detail")

@login_required
@require_POST
def update_cart_item(request, item_id):
    cart_item = get_object_or_404(CartItem, pk=item_id, cart__customer=request.user)
    try:
        quantity = int(request.POST.get("quantity", 1))
    except (ValueError, TypeError):
        quantity = 1

    if quantity <= 0:
        cart_item.delete()
        messages.info(request, "Item removed from your cart.")
    else:
        if hasattr(cart_item.product, "stock") and cart_item.product.stock is not None:
            quantity = min(quantity, cart_item.product.stock)
        cart_item.quantity = quantity
        cart_item.save(update_fields=["quantity"])
        messages.success(request, "Cart updated.")

    return redirect("transactions:cart_detail")

@login_required
@require_POST
def reduce_cart_item(request, item_id):
    cart_item = get_object_or_404(CartItem, pk=item_id, cart__customer=request.user)
    new_quantity = cart_item.quantity - 1

    if new_quantity <= 0:
        cart_item.delete()
        messages.info(request, "Item removed from your cart.")
    else:
        if hasattr(cart_item.product, "stock") and cart_item.product.stock is not None:
            new_quantity = min(new_quantity, cart_item.product.stock)
        cart_item.quantity = new_quantity
        cart_item.save(update_fields=["quantity"])
        messages.success(request, "Cart updated.")

    return redirect("transactions:cart_detail")


@login_required
@require_POST
def remove_cart_item(request, item_id):
    cart_item = get_object_or_404(CartItem, pk=item_id, cart__customer=request.user)
    cart_item.delete()
    messages.info(request, "Item removed from your cart.")
    return redirect("transactions:cart_detail")

@login_required
@require_POST
def clear_cart(request):
    cart = get_object_or_404(Cart, customer=request.user)
    cart.items.all().delete()  # type: ignore
    messages.info(request, "Your cart has been cleared.")
    return redirect("transactions:cart_detail")


@login_required
def customer_orders_list(request):
    my_orders = list(
        Order.objects.filter(customer=request.user)
        .select_related("store", "store__owner")
        .prefetch_related("items__product")
        .order_by("-created_at")
    )
    support_email = getattr(settings, "SUPPORT_EMAIL", "support@aluspotlight.com")
    for order in my_orders:
        vendor_email = order.store.contact_email or order.store.owner.email
        edit_subject = quote(f"Edit request for order {order.order_number}")
        edit_body = quote(
            f"Hello {order.store.name},\n\n"
            f"I would like to request a change to order {order.order_number}."
        )
        report_subject = quote(f"[Issue Report] Order {order.order_number}")
        order.edit_request_url = (
            f"mailto:{vendor_email}?subject={edit_subject}&body={edit_body}"
            if vendor_email
            else ""
        )  # type: ignore[attr-defined]
        order.report_url = f"mailto:{support_email}?subject={report_subject}"  # type: ignore[attr-defined]

    return render(
        request,
        "transactions/customer_orders.html",
        {"orders": my_orders},
    )


@login_required
@require_POST
def cancel_customer_order(request, order_id):
    order = get_object_or_404(
        Order.objects.select_related("store"),
        pk=order_id,
        customer=request.user,
    )
    if not order.can_customer_cancel:
        messages.error(request, "Only pending orders can be cancelled.")
    else:
        try:
            order.change_status(
                Order.Status.CANCELLED,
                by=request.user,
                note="Cancelled by customer",
            )
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
        else:
            messages.success(request, "Your order has been cancelled.")
    return redirect("transactions:customer-orders")


@login_required
@require_POST
def delete_customer_order(request, order_id):
    order = get_object_or_404(
        Order,
        pk=order_id,
        customer=request.user,
    )
    if order.status != Order.Status.CANCELLED:
        messages.error(request, "Only cancelled orders can be deleted.")
        return redirect("transactions:customer-orders")

    try:
        order.delete()
    except ProtectedError:
        messages.error(
            request,
            "This order cannot be deleted because it is linked to a review.",
        )
    else:
        messages.success(request, "The cancelled order has been deleted.")
    return redirect("transactions:customer-orders")


@login_required
def customer_bookings_list(request):
    tracking_reference = request.GET.get("ref", "").strip()
    bookings = Booking.objects.filter(customer=request.user)
    if tracking_reference:
        bookings = bookings.filter(reference=tracking_reference)

    my_bookings = list(
        bookings
        .select_related("service", "service__store", "service__store__owner", "slot")
        .order_by("-created_at")
    )
    support_email = getattr(settings, "SUPPORT_EMAIL", "support@aluspotlight.com")
    for booking in my_bookings:
        vendor_email = booking.service.store.contact_email or booking.service.store.owner.email
        edit_subject = quote(f"Edit request for booking {booking.reference}")
        edit_body = quote(
            f"Hello {booking.service.store.name},\n\n"
            f"I would like to request a change to booking {booking.reference} "
            f"for {booking.service.name}."
        )
        report_subject = quote(f"[Issue Report] Booking {booking.reference}")
        booking.edit_request_url = ( # type: ignore
            f"mailto:{vendor_email}?subject={edit_subject}&body={edit_body}"
            if vendor_email
            else ""
        )
        booking.report_url = f"mailto:{support_email}?subject={report_subject}" # type: ignore

    return render(
        request,
        "transactions/customer_bookings.html",
        {"bookings": my_bookings, "tracking_reference": tracking_reference},
    )


@login_required
@require_POST
def cancel_customer_booking(request, booking_id):
    booking = get_object_or_404(
        Booking.objects.select_related("service", "slot"),
        pk=booking_id,
        customer=request.user,
    )
    try:
        booking.cancel_by_customer()
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
    else:
        messages.success(request, "Your booking has been cancelled.")
    return redirect("transactions:customer-bookings")


@login_required
@require_POST
def delete_customer_booking(request, booking_id):
    booking = get_object_or_404(Booking, pk=booking_id, customer=request.user)
    if booking.status not in (
        Booking.Status.CANCELLED_BY_CUSTOMER,
        Booking.Status.CANCELLED_BY_VENDOR,
    ):
        messages.error(request, "Only cancelled bookings can be deleted.")
        return redirect("transactions:customer-bookings")

    try:
        booking.delete()
    except ProtectedError:
        messages.error(
            request,
            "This booking cannot be deleted because it is linked to a review.",
        )
    else:
        messages.success(request, "The cancelled booking has been deleted.")
    return redirect("transactions:customer-bookings")



@login_required
def create_booking(request, store_slug, service_slug):
    store = Store.objects.filter(
        slug=store_slug,
        status=Store.Status.ACTIVE,
    ).first()
    if not store or not store.accepts_bookings:
        return redirect("stores-home")

    service = Service.objects.filter(
        slug=service_slug,
        store=store,
        is_available=True,
    ).first()
    if not service:
        return redirect("stores-home")

    slots = AvailabilitySlot.objects.filter(
        service=service,
        is_active=True,
    ).order_by("start_at")

    default_phone = getattr(request.user, "phone", "")
    form_data = {
        "customer_phone": default_phone,
        "seats": 1,
        "customer_note": "",
        "slot_id": "",
    }
    form_error = ""

    if request.method == "POST":
        form_data.update({
            "customer_phone": request.POST.get("customer_phone", "").strip(),
            "seats": request.POST.get("seats", "1").strip(),
            "customer_note": request.POST.get("customer_note", "").strip(),
            "slot_id": request.POST.get("slot_id", "").strip(),
        })

        try:
            seats = int(form_data["seats"])
        except (ValueError, TypeError):
            seats = 0

        if not form_data["customer_phone"]:
            form_error = "Enter a phone number so the provider can contact you."
        elif seats < 1:
            form_error = "Choose at least one seat."
        elif not form_data["slot_id"].isdigit():
            form_error = "Choose an available appointment time."
        else:
            slot = slots.filter(pk=form_data["slot_id"]).first()
            if not slot:
                form_error = "That time is no longer available. Please choose another."
            else:
                try:
                    with transaction.atomic():
                        booking = slot.book(
                            customer=request.user,
                            seats=seats,
                            note=form_data["customer_note"],
                            phone=form_data["customer_phone"],
                        )
                        customer_name = request.user.get_full_name() or request.user.email
                        portal_message = (
                            f"New booking request from {customer_name}\n"
                            f"Service: {service.name}\n"
                            f"Date and time: {booking.start_at:%a, %d %b %Y, %H:%M}\n"
                            f"People: {booking.seats}\n"
                            f"Phone/WhatsApp: {booking.customer_phone}\n"
                            f"Customer email: {request.user.email}\n"
                            f"Customer note: {booking.customer_note or 'None'}\n"
                            f"Estimated total: MUR {booking.total_price}"
                        )
                        VendorNotification.objects.create(
                            store=store,
                            title=f"New booking {booking.reference}",
                            message=portal_message,
                        )
                        transaction.on_commit(
                            lambda: dispatch_booking_notifications_async(
                                customer_name,
                                booking,
                                portal_message,
                                email_fallback_fn=lambda b: _send_booking_notifications(request, b),
                                delay_seconds=3.0,
                            )
                        )
                except ValidationError as error:
                    form_error = " ".join(error.messages)
                else:
                    messages.success(request, "Your booking request has been submitted.")
                    return render(
                        request,
                        "transactions/booking_success.html",
                        {"booking": booking},
                    )

    context = {
        "store": store,
        "service": service,
        "slots": slots,
        "default_name": request.user.get_full_name() or request.user.email,
        "default_email": request.user.email,
        "form_data": form_data,
        "form_error": form_error,
    }
    return render(request, "transactions/create_booking.html", context)


def _send_booking_notifications(request, booking):
    store = booking.service.store
    vendor_email = store.contact_email or store.owner.email
    sender = getattr(settings, "DEFAULT_FROM_EMAIL", "The Spotlight <e.mugisha7@alustudent.com>")
    base_url = request.build_absolute_uri("/").rstrip("/")
    store_logo_url = _abs_url(base_url, store.logo.url) if store.logo else ""
    service_image_url = (
        _abs_url(base_url, booking.service.image.url) if booking.service.image else ""
    )
    common_context = {
        "booking": booking,
        "customer": booking.customer,
        "service": booking.service,
        "store": store,
        "store_logo_url": store_logo_url,
        "service_image_url": service_image_url,
        "store_url": _abs_url(
            base_url,
            reverse("core:store_detail", kwargs={"slug": store.slug}),
        ),
        "global_track_url": _abs_url(
            base_url,
            reverse("transactions:customer-bookings"),
        ) + f"?ref={booking.reference}",
    }

    email_jobs = [
        (
            booking.customer.email,
            f"[The Spotlight] Booking request received — {booking.reference}",
            "emails/customer_booking_confirmation.html",
            common_context,
        ),
        (
            vendor_email,
            f"[The Spotlight] New booking request — {booking.reference}",
            "emails/vendor_new_booking.html",
            common_context,
        ),
    ]

    for recipient, subject, template_name, context in email_jobs:
        if not recipient:
            continue
        html_body = render_to_string(template_name, context)
        message = EmailMultiAlternatives(
            subject=subject,
            body=strip_tags(html_body),
            from_email=sender,
            to=[recipient],
        )
        message.attach_alternative(html_body, "text/html")
        if not message.send(fail_silently=True):
            logger.warning(
                "Could not send booking notification email for booking %s.",
                booking.reference,
            )


# ==========================================
# 2. BUSINESS OWNER VIEWS (Fulfillment & Management)
# ==========================================

@login_required
def owner_orders_list(request):
  
  store = Store.objects.filter(vendor__user=request.user).first()
  if not store:
    return redirect('store-dashboard')

  orders = Order.objects.filter(store=store).order_by('-created_at')
  context = {'store': store, 'orders': orders}
  return render(request, 'transactions/owner_orders.html', context)


@login_required
def owner_bookings_list(request):
  
  store = Store.objects.filter(vendor__user=request.user).first()
  if not store:
    return redirect('store-dashboard')

  bookings = Booking.objects.filter(store=store).order_by('-booking_date')
  context = {'store': store, 'bookings': bookings}
  return render(request, 'transactions/owner_bookings.html', context)


@login_required
def update_order_status(request, order_id):
  
  order = Order.objects.filter(id=order_id, store__vendor__user=request.user).first()
  if not order:
    return redirect('store-dashboard')

  if request.method == 'POST':
    new_status = request.POST.get('status')
    if new_status:
      order.status = new_status
      order.save(update_fields=['status'])

  return redirect('owner-orders')


@login_required
def update_booking_status(request, booking_id):
  
  booking = Booking.objects.filter(id=booking_id, store__vendor__user=request.user).first()
  if not booking:
    return redirect('store-dashboard')

  if request.method == 'POST':
    new_status = request.POST.get('status')
    if new_status:
      booking.status = new_status
      booking.save(update_fields=['status'])

  return redirect('owner-bookings')