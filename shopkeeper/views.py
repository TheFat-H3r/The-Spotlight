import csv
from decimal import Decimal
from datetime import date, datetime, time, timedelta
import json
from django.apps import apps
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models.functions import TruncDate, TruncMonth
from django.forms import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, render, redirect
from django.contrib import messages
from django.db.models import F, Avg, Count, Q, DecimalField, ExpressionWrapper, Sum

from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from marketing.models import Advertisement, Announcement
from operations.models import AdminNotification, CommissionPlan, Complaint, Payout, StoreSubscription
from shopkeeper.context_processors import _resolve_business_mode
from shopkeeper.forms import DAYS_OF_WEEK, SellerComplaintForm, StoreProfileForm, StoreSettingsForm, VerificationComplaintForm, ProductForm, AvailabilitySlotForm, BulkSlotGeneratorForm, ServiceForm, AdvertisementForm, AnnouncementForm
from stores.models import Category, Product, Review, Service, Store
from transactions.models import AvailabilitySlot, Booking, Order, VendorNotification

ZERO = Decimal("0.00")
def _get_vendor_store(
    request: HttpRequest,
    *,
    require_store: bool = True,
) -> tuple[Store | None, HttpResponse | None]:
    """
    Verify vendor access and fetch their single store.
    Returns (store, None) on success, or (None, redirect_response) if blocked/missing.
    """
    user = request.user
    if getattr(user, "role", None) == "customer" and not user.is_staff: # type: ignore
        return None, redirect("core:home")

    store = (
        Store.objects.filter(owner=user)
        .select_related("business_type")
        .prefetch_related("categories")
        .first()
    )
    if require_store and not store:
        messages.warning(request, "Please create your store profile first.")
        return None, redirect("shopkeeper:store_profile")

    return store, None

def _get_seller_store(request):
    """
    Resolve the authenticated seller's store.
    Adapt this to match your store ownership / active-store session pattern.
    """
    if hasattr(request, "store") and request.store is not None:
        return request.store
    store = Store.objects.filter(owner=request.user).first()
    if not store:
        raise PermissionDenied("You do not have an active store dashboard.")
    return store

def _resolve_order_amount(order):
    if order.total and order.total > ZERO:
        return order.total
    total = ZERO
    for item in order.items.all():
        unit_price = (
            getattr(item, "unit_price", None)
            or getattr(item, "price", None)
            or (getattr(item.product, "price", None) if getattr(item, "product", None) else None)
            or ZERO
        )
        qty = getattr(item, "quantity", 1) or 1
        total += Decimal(str(unit_price)) * qty
    return total


def _resolve_booking_amount(booking):
    if booking.total_price and booking.total_price > ZERO:
        return booking.total_price
    starting_price = getattr(booking.service, "starting_price", None) or ZERO
    seats = getattr(booking, "seats", 1) or 1
    return Decimal(str(starting_price)) * seats

def _require_product_store(request: HttpRequest) -> tuple[Store | None, HttpResponse | None]:
    """
    Ensures the vendor has an active/registered store that supports products
    (store_type in {'products', 'both'}). Redirects service-only stores away.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return None, redirect_response or redirect("shopkeeper:store_profile")

    if not store.accepts_orders:
        messages.warning(
            request,
            "Product catalog management is only available for product-based stores.",
        )
        return None, redirect("shopkeeper:home")

    return store, None

def _require_service_store(request: HttpRequest) -> tuple[Store | None, HttpResponse | None]:
    """
    Ensures the vendor has a registered store that supports services/bookings
    (store_type in {'services', 'both'}). Redirects product-only stores away.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return None, redirect_response or redirect("shopkeeper:store_profile")

    if not store.accepts_bookings:
        messages.warning(
            request,
            "Service and appointment slot management is only available for service-based stores.",
        )
        return None, redirect("shopkeeper:home")

    return store, None

def _pct_change(current_val, previous_val):
    if previous_val > ZERO:
        return round(((current_val - previous_val) / previous_val) * Decimal("100"), 1)
    if current_val > ZERO:
        return Decimal("100.0")
    return Decimal("0.0")

@login_required
def home(request):
    """
    Single-store vendor dashboard adapted dynamically to the store's business type
    (Product business vs. Service business vs. Both).
    """
    vendor = request.user

    # Prevent pure customer accounts from accessing the vendor dashboard
    if getattr(vendor, "role", None) == "customer" and not vendor.is_staff:
        return redirect("core:home")

    store = (
        Store.objects.filter(owner=vendor)
        .select_related("business_type")
        .first()
    )
    business_mode = _resolve_business_mode(store)
    is_service_business = business_mode in ("service", "both")
    is_product_business = business_mode in ("product", "both")

    today = timezone.localdate()
    now = timezone.now()
    tz = timezone.get_current_timezone()
    first_day = today - timedelta(days=6)

    # Defaults if the vendor has not created their store yet
    if not store:
        context = {
            "store": None,
            "business_mode": business_mode,
            "is_service_business": is_service_business,
            "is_product_business": is_product_business,
            "today": today,
        }
        return render(request, "shopkeeper/home.html", context)

    # Shared: Reviews & Notifications
    reviews = Review.objects.filter(store=store, status=Review.Status.PUBLISHED)
    review_stats = reviews.aggregate(
        average=Avg("overall_rating"),
        review_count=Count("id"),
    )
    recent_reviews = (
        reviews.select_related("store", "product", "service", "author")
        .order_by("-created_at")[:6]
    )

    notifications = VendorNotification.objects.filter(store=store)
    unread_notifications = notifications.filter(is_read=False).count()
    recent_notifications = notifications.select_related(
        "store", "order"
    ).order_by("-created_at")[:5]

    # Seven-day completed revenue trend accumulator
    daily_data = {}

    def _record_daily_sale(sale_dt, amount):
        if not sale_dt:
            return
        sale_day = timezone.localtime(sale_dt, tz).date()
        if first_day <= sale_day <= today:
            bucket = daily_data.setdefault(sale_day, {"value": ZERO, "count": 0})
            bucket["value"] += amount
            bucket["count"] += 1

    # Product business data
    product_stats = {"total_count": 0, "available_count": 0}
    order_stats = {
        "total_count": 0,
        "pending": 0,
        "processing": 0,
        "completed": 0,
        "completed_value": ZERO,
        "paid_value": ZERO,
    }
    low_stock_products = []
    recent_orders = []

    if is_product_business:
        products = Product.objects.filter(store=store)
        product_stats = products.aggregate(
            total_count=Count("id"),
            available_count=Count("id", filter=Q(is_available=True)),
        )
        low_stock_products = (
            products.filter(is_available=True, stock__lte=5)
            .select_related("store")
            .order_by("stock", "name")[:6]
        )

        orders = Order.objects.filter(store=store)
        counts = orders.aggregate(
            total_count=Count("id"),
            pending=Count("id", filter=Q(status=Order.Status.PENDING)),
            processing=Count(
                "id",
                filter=Q(status__in=[Order.Status.CONFIRMED, Order.Status.PREPARING]),
            ),
            completed=Count("id", filter=Q(status=Order.Status.COMPLETED)),
        )
        order_stats.update(counts)

        completed_orders = (
            orders.filter(status=Order.Status.COMPLETED)
            .prefetch_related("items", "items__product")
        )
        for order in completed_orders:
            amount = _resolve_order_amount(order)
            order_stats["completed_value"] += amount
            if order.payment_status == Order.PaymentStatus.PAID:
                order_stats["paid_value"] += amount
            sale_date = order.completed_at or getattr(order, "updated_at", None) or order.created_at
            _record_daily_sale(sale_date, amount)

        recent_orders = (
            orders.select_related("store", "customer")
            .order_by("-created_at")[:100]
        )

    # Service business data
    service_stats = {"total_count": 0, "available_count": 0}
    booking_stats = {
        "total_count": 0,
        "pending": 0,
        "confirmed": 0,
        "completed": 0,
        "completed_value": ZERO,
    }
    recent_bookings = []
    upcoming_slots = []

    if is_service_business:
        services = Service.objects.filter(store=store)
        service_stats = services.aggregate(
            total_count=Count("id"),
            available_count=Count("id", filter=Q(is_available=True)),
        )

        bookings = Booking.objects.filter(service__store=store)
        counts = bookings.aggregate(
            total_count=Count("id"),
            pending=Count("id", filter=Q(status=Booking.Status.PENDING)),
            confirmed=Count("id", filter=Q(status=Booking.Status.CONFIRMED)),
            completed=Count("id", filter=Q(status=Booking.Status.COMPLETED)),
        )
        booking_stats.update(counts)

        completed_bookings = (
            bookings.filter(status=Booking.Status.COMPLETED)
            .select_related("service")
        )
        for booking in completed_bookings:
            amount = _resolve_booking_amount(booking)
            booking_stats["completed_value"] += amount
            sale_date = (
                booking.completed_at
                or getattr(booking, "updated_at", None)
                or booking.created_at
            )
            _record_daily_sale(sale_date, amount)

        recent_bookings = (
            bookings.select_related("service", "customer", "slot", "service__store")
            .order_by("-created_at")[:100]
        )

        try:
            SlotModel = Booking._meta.get_field("slot").related_model
            assert SlotModel is not None
            upcoming_slots = (
                SlotModel.objects.filter(service__store=store, start_at__gte=now)
                .select_related("service")
                .order_by("start_at")[:6]
            )
        except Exception:
            upcoming_slots = []

    sales_chart = []
    for offset in range(7):
        day = first_day + timedelta(days=offset)
        day_data = daily_data.get(day, {"value": ZERO, "count": 0})
        sales_chart.append({
            "label": day.strftime("%a"),
            "date": day,
            "value": float(day_data["value"]),
            "count": day_data["count"],
        })

    chart_max = max((item["value"] for item in sales_chart), default=0)
    for item in sales_chart:
        if chart_max > 0 and item["value"] > 0:
            item["bar_height"] = max(8, int((item["value"] / chart_max) * 100))
        else:
            item["bar_height"] = 2

    completed_order_value = order_stats["completed_value"] or ZERO
    completed_booking_value = booking_stats["completed_value"] or ZERO
    completed_revenue = completed_order_value + completed_booking_value

    context = {
        "store": store,
        "business_mode": business_mode,
        "is_service_business": is_service_business,
        "is_product_business": is_product_business,

        # Product metrics
        "total_products": product_stats["total_count"] or 0,
        "available_products": product_stats["available_count"] or 0,
        "low_stock_products": low_stock_products,
        "total_orders": order_stats["total_count"] or 0,
        "pending_orders": order_stats["pending"] or 0,
        "processing_orders": order_stats["processing"] or 0,
        "completed_orders_count": order_stats["completed"] or 0,
        "completed_order_value": completed_order_value,
        "paid_order_value": order_stats["paid_value"] or ZERO,
        "recent_orders": recent_orders,

        # Service metrics
        "total_services": service_stats["total_count"] or 0,
        "available_services": service_stats["available_count"] or 0,
        "total_bookings": booking_stats["total_count"] or 0,
        "pending_bookings": booking_stats["pending"] or 0,
        "confirmed_bookings": booking_stats["confirmed"] or 0,
        "completed_bookings": booking_stats["completed"] or 0,
        "completed_booking_value": completed_booking_value,
        "recent_bookings": recent_bookings,
        "upcoming_slots": upcoming_slots,

        # Shared metrics
        "completed_revenue": completed_revenue,
        "average_rating": review_stats["average"] or ZERO,
        "total_reviews": review_stats["review_count"] or 0,
        "unread_notifications": unread_notifications,
        "recent_notifications": recent_notifications,
        "recent_reviews": recent_reviews,
        "sales_chart": sales_chart,
        "today": today,
    }

    return render(request, "shopkeeper/home.html", context)



# --- OVERVIEW & NOTIFICATIONS ---
@login_required
def analytics_reports(request):
    store = _get_seller_store(request)
    is_service = getattr(getattr(store, "business_type", None), "store_type", "products") == "services"

    # 1. Resolve date range from ?period=7d|30d|year
    period = request.GET.get("period", "30d")
    now = timezone.now()

    if period == "7d":
        start_date = now - timedelta(days=7)
        period_label = "Last 7 Days"
        trunc_fn = TruncDate
        date_fmt = "%b %d"
    elif period == "year":
        start_date = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        period_label = "This Year"
        trunc_fn = TruncMonth
        date_fmt = "%b %Y"
    else:
        period = "30d"
        start_date = now - timedelta(days=30)
        period_label = "Last 30 Days"
        trunc_fn = TruncDate
        date_fmt = "%b %d"

    # 2. Query metrics, trend data, and top items based on store.business_type
    top_items_list = []

    if is_service:
        qs = Booking.objects.filter(service__store=store, created_at__gte=start_date)
        completed_qs = qs.filter(status="completed")

        aggregates = qs.aggregate(
            total_count=Count("id"),
            completed_count=Count("id", filter=Q(status="completed")),
            cancelled_count=Count("id", filter=Q(status="cancelled")),
            revenue=Sum("total_price", filter=Q(status="completed")),
        )

        trend_rows = (
            completed_qs.annotate(bucket=trunc_fn("created_at"))
            .values("bucket")
            .annotate(revenue=Sum("total_price"), count=Count("id"))
            .order_by("bucket")
        )

        top_items = (
            completed_qs.values("service__name")
            .annotate(units=Count("id"), revenue=Sum("total_price"))
            .order_by("-revenue")[:5]
        )
        top_items_list = [
            {
                "name": row["service__name"] or "Unnamed Service",
                "units": row["units"] or 0,
                "revenue": row["revenue"] or Decimal("0.00"),
            }
            for row in top_items
        ]
    else:
        qs = Order.objects.filter(store=store, created_at__gte=start_date)
        completed_qs = qs.filter(status="completed")

        aggregates = qs.aggregate(
            total_count=Count("id"),
            completed_count=Count("id", filter=Q(status="completed")),
            cancelled_count=Count("id", filter=Q(status="cancelled")),
            revenue=Sum("total", filter=Q(status="completed")),
        )

        trend_rows = (
            completed_qs.annotate(bucket=trunc_fn("created_at"))
            .values("bucket")
            .annotate(revenue=Sum("total"), count=Count("id"))
            .order_by("bucket")
        )

        # Safely resolve Order.items whether it is an OrderItem FK or a Product M2M
        items_field = Order._meta.get_field("items")
        item_model = items_field.related_model
        assert item_model is not None
        item_field_names = {f.name for f in item_model._meta.get_fields()}

        if "product" in item_field_names and "quantity" in item_field_names:
            line_field = next(
                (
                    f
                    for f in ("subtotal", "line_total", "total_price", "total")
                    if f in item_field_names
                ),
                None,
            )
            if line_field:
                top_items = (
                    completed_qs.values("items__product__name")
                    .annotate(
                        units=Sum("items__quantity"),
                        revenue=Sum(f"items__{line_field}"),
                    )
                    .order_by("-revenue")[:5]
                )
            elif "price" in item_field_names or "unit_price" in item_field_names:
                price_field = "unit_price" if "unit_price" in item_field_names else "price"
                top_items = (
                    completed_qs.values("items__product__name")
                    .annotate(
                        units=Sum("items__quantity"),
                        revenue=Sum(
                            ExpressionWrapper(
                                F("items__quantity") * F(f"items__{price_field}"),
                                output_field=DecimalField(max_digits=12, decimal_places=2),
                            )
                        ),
                    )
                    .order_by("-revenue")[:5]
                )
            else:
                top_items = (
                    completed_qs.values("items__product__name")
                    .annotate(units=Sum("items__quantity"), revenue=Sum("total"))
                    .order_by("-units")[:5]
                )

            top_items_list = [
                {
                    "name": row["items__product__name"] or "Product",
                    "units": row["units"] or 0,
                    "revenue": row["revenue"] or Decimal("0.00"),
                }
                for row in top_items
            ]

        elif "name" in item_field_names:
            top_items = (
                completed_qs.values("items__name")
                .annotate(units=Count("items"), revenue=Sum("total"))
                .order_by("-units")[:5]
            )
            top_items_list = [
                {
                    "name": row["items__name"] or "Product",
                    "units": row["units"] or 0,
                    "revenue": row["revenue"] or Decimal("0.00"),
                }
                for row in top_items
            ]

    # 3. Compute KPI summary stats & format Chart.js payload
    total_revenue = aggregates["revenue"] or Decimal("0.00")
    total_count = aggregates["total_count"] or 0
    completed_count = aggregates["completed_count"] or 0
    cancelled_count = aggregates["cancelled_count"] or 0

    completion_rate = (
        round((completed_count / total_count) * 100, 1) if total_count > 0 else 0.0
    )
    avg_order_value = (
        (total_revenue / completed_count).quantize(Decimal("0.01"))
        if completed_count > 0
        else Decimal("0.00")
    )

    chart_labels = [row["bucket"].strftime(date_fmt) for row in trend_rows if row["bucket"]]
    chart_revenues = [float(row["revenue"] or 0) for row in trend_rows if row["bucket"]]
    chart_counts = [row["count"] for row in trend_rows if row["bucket"]]

    return render(
        request,
        "shopkeeper/analytics.html",
        {
            "page_title": "Analytics & Reports",
            "store": store,
            "is_service": is_service,
            "period": period,
            "period_label": period_label,
            "total_revenue": total_revenue,
            "total_orders_or_bookings": completed_count,
            "total_initiated": total_count,
            "cancelled_count": cancelled_count,
            "completion_rate": f"{completion_rate}%",
            "avg_order_value": avg_order_value,
            "top_items": top_items_list,
            "chart_data": {
                "labels": chart_labels,
                "revenues": chart_revenues,
                "counts": chart_counts,
            },
        },
    )


@login_required
def notifications_list(request):
    """
    Displays all store notifications (orders, bookings, reviews, system updates)
    with category tabs, read/unread status, and DataTables search/sort.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    category = request.GET.get("category", "all").strip().lower()
    base_qs = VendorNotification.objects.filter(store=store).select_related("order")

    counts = base_qs.aggregate(
        all=Count("id"),
        unread=Count("id", filter=Q(is_read=False)),
        orders=Count(
            "id",
            filter=Q(order__isnull=False) | Q(title__icontains="order"),
        ),
        bookings=Count("id", filter=Q(title__icontains="booking")),
        reviews=Count("id", filter=Q(title__icontains="review")),
    )

    notifications = base_qs.order_by("-created_at")

    if category == "unread":
        notifications = notifications.filter(is_read=False)
    elif category == "orders":
        notifications = notifications.filter(
            Q(order__isnull=False) | Q(title__icontains="order")
        )
    elif category == "bookings":
        notifications = notifications.filter(title__icontains="booking")
    elif category == "reviews":
        notifications = notifications.filter(title__icontains="review")

    context = {
        "store": store,
        "page_title": "Notifications",
        "notifications": notifications[:500],
        "category_filter": category,
        "counts": {
            "all": counts["all"] or 0,
            "unread": counts["unread"] or 0,
            "orders": counts["orders"] or 0,
            "bookings": counts["bookings"] or 0,
            "reviews": counts["reviews"] or 0,
        },
    }
    return render(request, "shopkeeper/notifications.html", context)


@login_required
@require_POST
def notification_mark_read(request, pk):
    """Marks a single notification as read and optionally redirects to its target."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    notification = get_object_or_404(VendorNotification, store=store, pk=pk)
    if not notification.is_read:
        notification.is_read = True
        notification.save(update_fields=["is_read"])

    next_url = request.POST.get("next")
    if next_url:
        return redirect(next_url)

    return redirect("shopkeeper:notifications")


@login_required
@require_POST
def notification_mark_all_read(request):
    """Marks all unread notifications for the current store as read."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    updated = VendorNotification.objects.filter(store=store, is_read=False).update(
        is_read=True
    )
    if updated:
        messages.success(request, f"Marked {updated} notification(s) as read.")
    else:
        messages.info(request, "All notifications are already read.")

    return redirect("shopkeeper:notifications")


@login_required
@require_POST
def notification_delete(request, pk):
    """Deletes a single notification."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    notification = get_object_or_404(VendorNotification, store=store, pk=pk)
    notification.delete()
    messages.success(request, "Notification removed.")
    return redirect("shopkeeper:notifications")


# --- MY STORE ---
@login_required
def store_profile(request):
    vendor = request.user
    store, redirect_response = _get_vendor_store(request, require_store=False)
    if redirect_response:
        return redirect_response

    is_creating = store is None

    if request.method == "POST":
        form = StoreProfileForm(request.POST, request.FILES, instance=store, owner=vendor)
        if form.is_valid():
            saved_store = form.save(commit=False)
            if is_creating:
                if Store.objects.filter(owner=vendor).exists():
                    messages.warning(request, "You already have a registered store.")
                    return redirect("shopkeeper:store_profile")
                saved_store.owner = vendor
            saved_store.save()
            form.save_m2m()

            if is_creating:
                messages.success(
                    request,
                    f"'{saved_store.name}' has been created as a Draft. Complete your settings and submit for verification.",
                )
            else:
                messages.success(request, "Store profile updated successfully.")
            return redirect("shopkeeper:store_profile")
    else:
        initial = {"contact_email": vendor.email} if is_creating else {}
        form = StoreProfileForm(instance=store, owner=vendor, initial=initial)

    return render(
        request,
        "shopkeeper/store/profile.html",
        {
            "store": store,
            "form": form,
            "is_creating": is_creating,
        },
    )


@login_required
def store_settings(request):
    """
    Operational settings tailored dynamically to Products, Services, or Both.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    if request.method == "POST":
        form = StoreSettingsForm(request.POST, instance=store)
        if form.is_valid():
            updated_store = form.save(commit=False)

            # Parse structured opening hours into JSON: {"mon": "09:00-17:00", "sun": null}
            hours_payload = {}
            for code, _label in DAYS_OF_WEEK:
                is_closed = request.POST.get(f"closed_{code}") == "on"
                open_time = (request.POST.get(f"open_{code}") or "").strip()
                close_time = (request.POST.get(f"close_{code}") or "").strip()
                if is_closed or not open_time or not close_time:
                    hours_payload[code] = None
                else:
                    hours_payload[code] = f"{open_time}-{close_time}"

            updated_store.opening_hours = hours_payload
            updated_store.save()
            messages.success(request, "Store operational settings saved.")
            return redirect("shopkeeper:store_settings")
    else:
        form = StoreSettingsForm(instance=store)

    # Prepare structured day rows for template rendering
    raw_hours = store.opening_hours or {}
    schedule_rows = []
    for code, label in DAYS_OF_WEEK:
        val = raw_hours.get(code)
        if val and "-" in str(val):
            open_str, close_str = str(val).split("-", 1)
            closed = False
        else:
            open_str, close_str = "09:00", "17:00"
            closed = True if code in raw_hours else False
        schedule_rows.append({
            "code": code,
            "label": label,
            "open": open_str.strip(),
            "close": close_str.strip(),
            "closed": closed,
        })

    return render(
        request,
        "shopkeeper/store/settings.html",
        {
            "store": store,
            "form": form,
            "schedule_rows": schedule_rows,
        },
    )


@login_required
def business_verification(request):
    """
    Read-only verification & moderation status page for the vendor,
    with a form to lodge a complaint or appeal to administrators.
    """
    vendor = request.user
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    # Fetch vendor's past complaints if Complaint model exists
    past_complaints = []
    ComplaintModel = None
    for app_label in ("operations", "stores", "marketplace", "transactions"):
        try:
            ComplaintModel = apps.get_model(app_label, "Complaint")
            break
        except LookupError:
            continue

    if ComplaintModel:
        filter_kwargs = {"store": store} if hasattr(ComplaintModel, "store") else {"user": vendor}
        past_complaints = list(ComplaintModel.objects.filter(**filter_kwargs).order_by("-created_at")[:10])

    if request.method == "POST":
        complaint_form = VerificationComplaintForm(request.POST)
        if complaint_form.is_valid():
            subject_label = dict(complaint_form.fields["subject"].choices)[ # type: ignore
                complaint_form.cleaned_data["subject"]
            ]
            body = complaint_form.cleaned_data["message"].strip()

            if ComplaintModel:
                create_kwargs = {}
                field_names = {f.name for f in ComplaintModel._meta.get_fields()}
                if "store" in field_names:
                    create_kwargs["store"] = store
                if "complainant" in field_names:
                    create_kwargs["complainant"] = vendor
                elif "user" in field_names:
                    create_kwargs["user"] = vendor
                if "subject" in field_names:
                    create_kwargs["subject"] = subject_label
                elif "title" in field_names:
                    create_kwargs["title"] = subject_label
                if "description" in field_names:
                    create_kwargs["description"] = body
                elif "message" in field_names:
                    create_kwargs["message"] = body
                ComplaintModel.objects.create(**create_kwargs)

            messages.success(
                request,
                "Your verification inquiry/complaint has been submitted to the admin team.",
            )
            return redirect("shopkeeper:store_verification")
    else:
        complaint_form = VerificationComplaintForm()

    location_label = (
        "Service / appointment location set"
        if store.accepts_bookings and not store.accepts_orders
        else (
            "Pickup & service location set"
            if store.accepts_bookings and store.accepts_orders
            else "Order pickup location set"
        )
    )

    checklist = [
        {"label": "Store name & business type configured", "done": bool(store.name and store.business_type_id)},
        {"label": "Store description added", "done": bool(store.description.strip())},
        {"label": "Store logo uploaded", "done": bool(store.logo)},
        {"label": "At least one category selected", "done": store.categories.exists()},
        {"label": "Contact phone or WhatsApp provided", "done": bool(store.contact_phone or store.whatsapp)},
        {"label": location_label, "done": bool(store.pickup_location.strip())},
    ]

    return render(
        request,
        "shopkeeper/store/verification.html",
        {
            "store": store,
            "complaint_form": complaint_form,
            "past_complaints": past_complaints,
            "checklist": checklist,
        },
    )

# --- PRODUCTS & INVENTORY ---
@login_required
def products_list(request):
    """
    Product catalog management for product-based stores (products or both).
    Supports creating a product, searching/filtering, and viewing KPIs.
    """
    store, redirect_response = _require_product_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    if request.method == "POST":
        form = ProductForm(request.POST, request.FILES, store=store)
        if form.is_valid():
            new_product = form.save()
            messages.success(request, f"Product '{new_product.name}' added to your store.")
            return redirect("shopkeeper:product_list")
        messages.error(request, "Please fix the errors below before adding the product.")
    else:
        form = ProductForm(store=store, initial={"is_available": True})

    qs = (
        Product.objects.filter(store=store)
        .select_related("category")
        .order_by("-is_featured", "-created_at")
    )

    # Optional query filters
    query = (request.GET.get("q") or "").strip()
    availability = (request.GET.get("availability") or "").strip()
    category_id = (request.GET.get("category") or "").strip()

    if query:
        qs = qs.filter(Q(name__icontains=query) | Q(description__icontains=query))
    if availability == "available":
        qs = qs.filter(is_available=True, stock__gt=0)
    elif availability == "out_of_stock":
        qs = qs.filter(stock=0)
    elif availability == "hidden":
        qs = qs.filter(is_available=False)
    if category_id.isdigit():
        qs = qs.filter(category_id=int(category_id))

    all_products = Product.objects.filter(store=store)
    aggregates = all_products.aggregate(
        total_stock=Sum("stock"),
        avg_rating=Avg("rating_average"),
    )

    stats = {
        "total_count": all_products.count(),
        "active_count": all_products.filter(is_available=True, stock__gt=0).count(),
        "low_stock_count": all_products.filter(stock__gt=0, stock__lte=5).count(),
        "out_of_stock_count": all_products.filter(stock=0).count(),
        "total_units": aggregates["total_stock"] or 0,
    }

    store_categories = (
        store.categories.all()
        if store.categories.exists()
        else Category.objects.filter(products__store=store).distinct()
    )

    return render(
        request,
        "shopkeeper/products/list.html",
        {
            "store": store,
            "products": qs,
            "form": form,
            "stats": stats,
            "store_categories": store_categories,
            "filters": {
                "q": query,
                "availability": availability,
                "category": category_id,
            },
            "open_create_modal": request.method == "POST" and not form.is_valid(),
        },
    )


@login_required
def product_edit(request, product_id: int):
    """Edit an existing product belonging to the vendor's store."""
    store, redirect_response = _require_product_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    product = get_object_or_404(Product, pk=product_id, store=store)

    if request.method == "POST":
        form = ProductForm(request.POST, request.FILES, instance=product, store=store)
        if form.is_valid():
            updated = form.save()
            messages.success(request, f"Updated '{updated.name}'.")
            return redirect("shopkeeper:product_list")
    else:
        form = ProductForm(instance=product, store=store)

    return render(
        request,
        "shopkeeper/products/form.html",
        {
            "store": store,
            "product": product,
            "form": form,
        },
    )


@login_required
@require_POST
def product_toggle_availability(request, product_id: int):
    """Quickly pause or re-enable product availability from the table."""
    store, redirect_response = _require_product_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    product = get_object_or_404(Product, pk=product_id, store=store)
    product.is_available = not product.is_available
    product.save(update_fields=["is_available", "updated_at"])

    state = "available" if product.is_available else "hidden from customers"
    messages.info(request, f"'{product.name}' is now {state}.")
    return redirect("shopkeeper:product_list")


@login_required
@require_POST
def product_delete(request, product_id: int):
    """Delete a product from the vendor's store."""
    store, redirect_response = _require_product_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    product = get_object_or_404(Product, pk=product_id, store=store)
    name = product.name
    product.delete()
    messages.success(request, f"Deleted product '{name}'.")
    return redirect("shopkeeper:product_list")

@login_required
def inventory_management(request):
    """
    Dedicated stock & inventory control for product-enabled stores.
    Supports quick single-product stock adjustments and bulk stock updates.
    """
    store, redirect_response = _require_product_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    if request.method == "POST":
        action = request.POST.get("action", "single_update")

        if action == "bulk_update":
            updated_count = 0
            products_by_id = {
                str(p.id): p for p in Product.objects.filter(store=store) # type: ignore
            }
            for key, raw_val in request.POST.items():
                if not key.startswith("stock_"):
                    continue
                prod_id = key.removeprefix("stock_")
                product = products_by_id.get(prod_id)
                if not product:
                    continue
                try:
                    new_stock = max(0, int(raw_val))
                except (TypeError, ValueError):
                    continue

                if product.stock != new_stock:
                    product.stock = new_stock
                    product.save(update_fields=["stock", "updated_at"])
                    updated_count += 1

            if updated_count:
                messages.success(
                    request,
                    f"Updated stock levels for {updated_count} product(s).",
                )
            else:
                messages.info(request, "No stock quantities were changed.")
            return redirect("shopkeeper:inventory_management")

        # Single-product adjustment (quick +restock / -deduct / exact set)
        product_id = request.POST.get("product_id")
        product = get_object_or_404(Product, pk=product_id, store=store)
        mode = request.POST.get("mode", "set")

        try:
            amount = int(request.POST.get("amount", 0))
        except (TypeError, ValueError):
            messages.error(request, "Please enter a valid whole number for stock.")
            return redirect("shopkeeper:inventory_management")

        if mode == "add":
            if amount <= 0:
                messages.error(request, "Restock amount must be greater than 0.")
                return redirect("shopkeeper:inventory_management")
            product.stock += amount
        elif mode == "subtract":
            if amount <= 0:
                messages.error(request, "Deduction amount must be greater than 0.")
                return redirect("shopkeeper:inventory_management")
            product.stock = max(0, product.stock - amount)
        else:
            if amount < 0:
                messages.error(request, "Stock cannot be negative.")
                return redirect("shopkeeper:inventory_management")
            product.stock = amount

        update_fields = ["stock", "updated_at"]
        if request.POST.get("auto_enable") == "on" and product.stock > 0 and not product.is_available:
            product.is_available = True
            update_fields.append("is_available")

        product.save(update_fields=update_fields)
        messages.success(
            request,
            f"Stock for '{product.name}' is now {product.stock} unit(s).",
        )
        return redirect("shopkeeper:inventory_management")

    # Filtering
    stock_filter = (request.GET.get("level") or "").strip()
    query = (request.GET.get("q") or "").strip()

    products_qs = (
        Product.objects.filter(store=store)
        .select_related("category")
        .annotate(
            inventory_value=ExpressionWrapper(
                F("price") * F("stock"),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            )
        )
        .order_by("stock", "name")
    )

    if query:
        products_qs = products_qs.filter(Q(name__icontains=query) | Q(category__name__icontains=query))
    if stock_filter == "out":
        products_qs = products_qs.filter(stock=0)
    elif stock_filter == "low":
        products_qs = products_qs.filter(stock__gt=0, stock__lte=5)
    elif stock_filter == "healthy":
        products_qs = products_qs.filter(stock__gt=5)

    all_products = Product.objects.filter(store=store)
    totals = all_products.annotate(
        line_value=ExpressionWrapper(
            F("price") * F("stock"),
            output_field=DecimalField(max_digits=14, decimal_places=2),
        )
    ).aggregate(
        total_units=Sum("stock"),
        total_value=Sum("line_value"),
    )

    inventory_stats = {
        "sku_count": all_products.count(),
        "total_units": totals["total_units"] or 0,
        "total_value": totals["total_value"] or Decimal("0.00"),
        "low_stock_count": all_products.filter(stock__gt=0, stock__lte=5).count(),
        "out_of_stock_count": all_products.filter(stock=0).count(),
    }

    return render(
        request,
        "shopkeeper/products/inventory.html",
        {
            "store": store,
            "products": products_qs,
            "stats": inventory_stats,
            "filters": {
                "level": stock_filter,
                "q": query,
            },
        },
    )

@login_required
def product_create(request):
    """Dedicated page for adding a new product (linked from sidebar 'Add New Product')."""
    store, redirect_response = _require_product_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    if request.method == "POST":
        form = ProductForm(request.POST, request.FILES, store=store)
        if form.is_valid():
            product = form.save()
            messages.success(request, f"Product '{product.name}' created successfully.")
            if request.POST.get("save_and_add_another"):
                return redirect("shopkeeper:product_create")
            return redirect("shopkeeper:product_list")
    else:
        form = ProductForm(store=store, initial={"is_available": True})

    return render(
        request,
        "shopkeeper/products/create.html",
        {
            "store": store,
            "form": form,
        },
    )


@login_required
def product_approvals(request):
    """
    Shows product listing visibility & readiness status for the vendor's store
    (e.g. products hidden/paused, out of stock, or awaiting store activation).
    """
    store, redirect_response = _require_product_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    products = (
        Product.objects.filter(store=store)
        .select_related("category")
        .order_by("is_available", "-created_at")
    )

    live_products = [p for p in products if store.is_public and p.is_available and p.stock > 0]
    paused_or_pending = [p for p in products if not (store.is_public and p.is_available and p.stock > 0)]

    return render(
        request,
        "shopkeeper/products/approvals.html",
        {
            "store": store,
            "live_products": live_products,
            "paused_or_pending": paused_or_pending,
        },
    )


# --- ORDERS ---
@login_required
def order_list(request, status="all"):
    """
    Lists store orders filtered by status ('all', 'pending', 'completed', 'cancelled')
    for client-side DataTables search, sort, and pagination.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    titles = {
        "all": "All Orders",
        "pending": "Pending Orders",
        "completed": "Completed Orders",
        "cancelled": "Cancelled Orders",
    }

    base_orders = Order.objects.filter(store=store)

    counts = base_orders.aggregate(
        all=Count("id"),
        pending=Count("id", filter=Q(status=Order.Status.PENDING)),
        in_progress=Count(
            "id",
            filter=Q(
                status__in=[
                    Order.Status.CONFIRMED,
                    Order.Status.PREPARING,
                    Order.Status.READY,
                ]
            ),
        ),
        completed=Count("id", filter=Q(status=Order.Status.COMPLETED)),
        cancelled=Count(
            "id",
            filter=Q(status__in=[Order.Status.CANCELLED, Order.Status.REJECTED]),
        ),
        completed_revenue=Sum("total", filter=Q(status=Order.Status.COMPLETED)),
    )

    orders = (
        base_orders.select_related("customer")
        .prefetch_related("items")
        .order_by("-created_at")
    )

    if status == "pending":
        orders = orders.filter(status=Order.Status.PENDING)
    elif status == "completed":
        orders = orders.filter(status=Order.Status.COMPLETED)
    elif status == "cancelled":
        orders = orders.filter(
            status__in=[Order.Status.CANCELLED, Order.Status.REJECTED]
        )

    fulfilment_filter = request.GET.get("fulfilment", "").strip()
    payment_filter = request.GET.get("payment", "").strip()

    if fulfilment_filter in dict(Order.Fulfilment.choices):
        orders = orders.filter(fulfilment_method=fulfilment_filter)

    if payment_filter in dict(Order.PaymentStatus.choices):
        orders = orders.filter(payment_status=payment_filter)

    context = {
        "store": store,
        "page_title": titles.get(status, "Orders"),
        "status_filter": status,
        "orders": orders[:500],
        "counts": {
            "all": counts["all"] or 0,
            "pending": counts["pending"] or 0,
            "in_progress": counts["in_progress"] or 0,
            "completed": counts["completed"] or 0,
            "cancelled": counts["cancelled"] or 0,
            "completed_revenue": counts["completed_revenue"] or ZERO,
        },
        "fulfilment_filter": fulfilment_filter,
        "payment_filter": payment_filter,
        "fulfilment_choices": Order.Fulfilment.choices,
        "payment_choices": Order.PaymentStatus.choices,
    }
    return render(request, "shopkeeper/orders/list.html", context)


@login_required
@require_POST
def order_update_status(request, order_number):
    """
    Transitions an order to a valid next status using Order.change_status().
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    order = get_object_or_404(Order, store=store, order_number=order_number)
    new_status = request.POST.get("new_status", "").strip()
    note = request.POST.get("note", "").strip()

    try:
        order.change_status(new_status=new_status, by=request.user, note=note)
        messages.success(
            request,
            f"Order #{order.order_number} updated to {order.get_status_display()}.",
        )
    except ValidationError as exc:
        messages.error(request, exc.message)

    next_url = request.POST.get("next") or request.META.get("HTTP_REFERER")
    if next_url:
        return redirect(next_url)
    return redirect("shopkeeper:order_list")


# --- SERVICES ---
@login_required
def service_list(request):
    """Service catalog management for service-enabled stores."""
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    now = timezone.now()
    qs = (
        Service.objects.filter(store=store)
        .select_related("category")
        .annotate(
            upcoming_slots_count=Count(
                "slots",
                filter=Q(slots__is_active=True, slots__start_at__gt=now),
                distinct=True,
            ),
            total_slots_count=Count("slots", distinct=True),
        )
        .order_by("-is_featured", "-created_at")
    )

    query = (request.GET.get("q") or "").strip()
    category_id = (request.GET.get("category") or "").strip()
    availability = (request.GET.get("availability") or "").strip()

    if query:
        qs = qs.filter(Q(name__icontains=query) | Q(description__icontains=query))
    if category_id.isdigit():
        qs = qs.filter(category_id=int(category_id))
    if availability == "available":
        qs = qs.filter(is_available=True)
    elif availability == "hidden":
        qs = qs.filter(is_available=False)
    elif availability == "no_slots":
        qs = qs.filter(upcoming_slots_count=0)

    all_services = Service.objects.filter(store=store)
    upcoming_slots_total = AvailabilitySlot.objects.filter(
        service__store=store,
        is_active=True,
        start_at__gt=now,
    ).count()

    stats = {
        "total_count": all_services.count(),
        "active_count": all_services.filter(is_available=True).count(),
        "featured_count": all_services.filter(is_featured=True).count(),
        "upcoming_slots": upcoming_slots_total,
    }

    store_categories = (
        store.categories.all()
        if store.categories.exists()
        else Category.objects.filter(services__store=store).distinct()
    )

    return render(
        request,
        "shopkeeper/services/list.html",
        {
            "store": store,
            "services": qs,
            "stats": stats,
            "store_categories": store_categories,
            "filters": {
                "q": query,
                "category": category_id,
                "availability": availability,
            },
        },
    )


@login_required
def service_create(request):
    """Add a new bookable service to the vendor's store."""
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    if request.method == "POST":
        form = ServiceForm(request.POST, request.FILES, store=store)
        if form.is_valid():
            service = form.save()
            messages.success(
                request,
                f"Service '{service.name}' created. Add availability slots so customers can book it.",
            )
            if request.POST.get("save_and_add_slots"):
                return redirect(f"{redirect('shopkeeper:create_slots').url}?service={service.id}")
            return redirect("shopkeeper:service_list")
    else:
        form = ServiceForm(store=store, initial={"is_available": True})

    return render(
        request,
        "shopkeeper/services/form.html",
        {
            "store": store,
            "form": form,
            "is_editing": False,
        },
    )


@login_required
def service_edit(request, service_id: int):
    """Edit an existing service belonging to the vendor's store."""
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    service = get_object_or_404(Service, pk=service_id, store=store)

    if request.method == "POST":
        form = ServiceForm(request.POST, request.FILES, instance=service, store=store)
        if form.is_valid():
            updated = form.save()
            messages.success(request, f"Updated service '{updated.name}'.")
            return redirect("shopkeeper:service_list")
    else:
        form = ServiceForm(instance=service, store=store)

    return render(
        request,
        "shopkeeper/services/form.html",
        {
            "store": store,
            "service": service,
            "form": form,
            "is_editing": True,
        },
    )


@login_required
@require_POST
def service_toggle_availability(request, service_id: int):
    """Pause or re-enable a service without deleting its slots."""
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    service = get_object_or_404(Service, pk=service_id, store=store)
    service.is_available = not service.is_available
    service.save(update_fields=["is_available", "updated_at"])

    state = "available for booking" if service.is_available else "paused"
    messages.info(request, f"'{service.name}' is now {state}.")
    return redirect("shopkeeper:service_list")


@login_required
@require_POST
def service_delete(request, service_id: int):
    """Delete a service from the vendor's store."""
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    service = get_object_or_404(Service, pk=service_id, store=store)
    name = service.name
    service.delete()
    messages.success(request, f"Deleted service '{name}'.")
    return redirect("shopkeeper:service_list")


@login_required
def service_categories(request):
    """
    Manage which marketplace categories this service store operates under
    and view service counts per category.
    """
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    if request.method == "POST":
        selected_ids = request.POST.getlist("categories")
        valid_categories = Category.objects.filter(pk__in=selected_ids)
        store.categories.set(valid_categories)
        messages.success(request, "Store service categories updated.")
        return redirect("shopkeeper:service_categories")

    all_categories = Category.objects.all().order_by("name")
    selected_ids = set(store.categories.values_list("id", flat=True))
    service_counts = dict(
        Service.objects.filter(store=store, category__isnull=False)
        .values_list("category_id")
        .annotate(cnt=Count("id"))
    )

    category_rows = [
        {
            "category": cat,
            "selected": cat.id in selected_ids,  # type: ignore
            "service_count": service_counts.get(cat.id, 0),  # type: ignore
        }
        for cat in all_categories
    ]

    return render(
        request,
        "shopkeeper/services/categories.html",
        {
            "store": store,
            "category_rows": category_rows,
        },
    )


@login_required
def service_approvals(request):
    """
    Shows which services are live for bookings vs. paused, missing future slots,
    or waiting on store activation.
    """
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    now = timezone.now()
    services = (
        Service.objects.filter(store=store)
        .select_related("category")
        .annotate(
            upcoming_slots_count=Count(
                "slots",
                filter=Q(slots__is_active=True, slots__start_at__gt=now),
                distinct=True,
            )
        )
        .order_by("is_available", "-created_at")
    )

    live_services = [
        s for s in services if store.is_public and s.is_available and s.upcoming_slots_count > 0  # type: ignore
    ]
    attention_services = [
        s for s in services if not (store.is_public and s.is_available and s.upcoming_slots_count > 0)  # type: ignore
    ]

    return render(
        request,
        "shopkeeper/services/service_approvals.html",
        {
            "store": store,
            "live_services": live_services,
            "attention_services": attention_services,
        },
    )


# --- SLOTS & SCHEDULE ---
@login_required
def manage_slots(request):
    """
    Manage all existing AvailabilitySlot entries (filter, block/unblock, delete).
    """
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    services_qs = Service.objects.filter(store=store).order_by("name")
    selected_service_id = (request.GET.get("service") or "").strip()
    timeframe = (request.GET.get("timeframe") or "upcoming").strip()
    now = timezone.now()

    slots_qs = (
        AvailabilitySlot.objects.filter(service__store=store)
        .select_related("service")
        .with_spots()  # type: ignore
    )

    if selected_service_id.isdigit():
        slots_qs = slots_qs.filter(service_id=int(selected_service_id))

    if timeframe == "past":
        slots_qs = slots_qs.filter(start_at__lte=now).order_by("-start_at")
    elif timeframe == "all":
        slots_qs = slots_qs.order_by("-start_at")
    else:
        slots_qs = slots_qs.filter(start_at__gt=now).order_by("start_at")

    all_store_slots = AvailabilitySlot.objects.filter(service__store=store)
    stats = {
        "upcoming_open": all_store_slots.filter(is_active=True, start_at__gt=now).count(),
        "blocked_upcoming": all_store_slots.filter(is_active=False, start_at__gt=now).count(),
        "past_total": all_store_slots.filter(start_at__lte=now).count(),
    }

    return render(
        request,
        "shopkeeper/services/manage_slots.html",
        {
            "store": store,
            "services": services_qs,
            "slots": slots_qs,
            "stats": stats,
            "filters": {
                "service": selected_service_id,
                "timeframe": timeframe,
            },
        },
    )


@login_required
def create_slots(request):
    """
    Create a single AvailabilitySlot (validated via AvailabilitySlot.full_clean())
    or bulk-generate recurring slots across a date range.
    """
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    services_qs = Service.objects.filter(store=store).order_by("name")
    selected_service_id = (request.GET.get("service") or request.POST.get("service") or "").strip()
    initial_service = (
        services_qs.filter(pk=int(selected_service_id)).first()
        if selected_service_id.isdigit()
        else services_qs.first()
    )

    single_form = AvailabilitySlotForm(
        store=store,
        initial={"service": initial_service, "is_active": True},
    )
    bulk_form = BulkSlotGeneratorForm(
        store=store,
        initial={"service": initial_service},
    )

    if request.method == "POST":
        action = request.POST.get("action", "single")

        if action == "bulk":
            bulk_form = BulkSlotGeneratorForm(request.POST, store=store)
            if bulk_form.is_valid():
                slots_to_create = bulk_form.build_slots()
                if slots_to_create:
                    AvailabilitySlot.objects.bulk_create(slots_to_create)
                    messages.success(
                        request,
                        f"Generated {len(slots_to_create)} non-overlapping slot(s).",
                    )
                    return redirect("shopkeeper:manage_slots")
                messages.warning(
                    request,
                    "No new future slots were created (either times were in the past or overlapped existing slots).",
                )
        else:
            single_form = AvailabilitySlotForm(request.POST, store=store)
            if single_form.is_valid():
                slot = single_form.save(commit=False)
                if slot.service.store_id != store.id:  # type: ignore
                    messages.error(request, "Invalid service selected.")
                    return redirect("shopkeeper:create_slots")
                try:
                    slot.full_clean()
                    slot.save()
                    messages.success(request, f"Created slot: {slot}.")
                    if request.POST.get("save_and_add_another"):
                        return redirect(f"{redirect('shopkeeper:create_slots').url}?service={slot.service_id}")
                    return redirect("shopkeeper:manage_slots")
                except ValidationError as exc:
                    for field, errs in exc.message_dict.items():
                        for err in errs:
                            if field in single_form.fields:
                                single_form.add_error(field, err)
                            else:
                                single_form.add_error(None, err)

    return render(
        request,
        "shopkeeper/services/create_slots.html",
        {
            "store": store,
            "services": services_qs,
            "single_form": single_form,
            "bulk_form": bulk_form,
        },
    )


@login_required
def working_hours(request):
    """
    Manage weekly working hours (`store.opening_hours`) and booking availability
    (`store.is_accepting_orders`) for service-based stores.
    """
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    if request.method == "POST":
        hours_payload = {}
        for code, _label in DAYS_OF_WEEK:
            is_closed = request.POST.get(f"closed_{code}") == "on"
            open_time = (request.POST.get(f"open_{code}") or "").strip()
            close_time = (request.POST.get(f"close_{code}") or "").strip()
            if is_closed or not open_time or not close_time:
                hours_payload[code] = None
            else:
                hours_payload[code] = f"{open_time}-{close_time}"

        store.opening_hours = hours_payload
        store.is_accepting_orders = request.POST.get("is_accepting_orders") == "on"
        store.save(update_fields=["opening_hours", "is_accepting_orders", "updated_at"])
        messages.success(request, "Working hours and booking availability updated.")
        return redirect("shopkeeper:working_hours")

    raw_hours = store.opening_hours or {}
    schedule_rows = []
    for code, label in DAYS_OF_WEEK:
        val = raw_hours.get(code)
        if val and "-" in str(val):
            open_str, close_str = str(val).split("-", 1)
            closed = False
        else:
            open_str, close_str = "09:00", "17:00"
            closed = True if code in raw_hours else False
        schedule_rows.append({
            "code": code,
            "label": label,
            "open": open_str.strip(),
            "close": close_str.strip(),
            "closed": closed,
        })

    return render(
        request,
        "shopkeeper/services/working_hours.html",
        {
            "store": store,
            "schedule_rows": schedule_rows,
        },
    )


@login_required
@require_POST
def service_slot_toggle(request, slot_id: int):
    """Block or unblock an AvailabilitySlot without deleting it."""
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    slot = get_object_or_404(AvailabilitySlot, pk=slot_id, service__store=store)
    slot.is_active = not slot.is_active
    slot.save(update_fields=["is_active", "updated_at"])

    state = "open for bookings" if slot.is_active else "blocked"
    messages.info(request, f"Slot ({slot.start_at:%d %b %H:%M}) is now {state}.")
    return redirect("shopkeeper:manage_slots")


@login_required
@require_POST
def service_slot_delete(request, slot_id: int):
    """Delete an unbooked AvailabilitySlot."""
    store, redirect_response = _require_service_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    slot = get_object_or_404(AvailabilitySlot, pk=slot_id, service__store=store)
    if slot.spots_taken > 0:
        messages.error(
            request,
            "This slot already has active bookings and cannot be deleted. Block it instead or cancel the bookings first.",
        )
        return redirect("shopkeeper:manage_slots")

    slot.delete()
    messages.success(request, "Availability slot removed.")
    return redirect("shopkeeper:manage_slots")


# --- BOOKINGS & SCHEDULE ---
@login_required
def booking_list(request, status="all"):
    """
    Lists store service bookings filtered by status ('all', 'pending', 'confirmed',
    'completed', 'cancelled') for client-side DataTables search, sort, and pagination.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    titles = {
        "all": "All Bookings",
        "pending": "Pending Booking Requests",
        "confirmed": "Confirmed Bookings",
        "completed": "Completed Bookings",
        "cancelled": "Cancelled & Rejected Bookings",
    }

    base_bookings = Booking.objects.filter(service__store=store)

    # Summary counts for tabs & KPI strip
    counts = base_bookings.aggregate(
        all=Count("id"),
        pending=Count("id", filter=Q(status=Booking.Status.PENDING)),
        confirmed=Count("id", filter=Q(status=Booking.Status.CONFIRMED)),
        completed=Count("id", filter=Q(status=Booking.Status.COMPLETED)),
        cancelled=Count(
            "id",
            filter=Q(
                status__in=[
                    Booking.Status.CANCELLED_BY_CUSTOMER,
                    Booking.Status.CANCELLED_BY_VENDOR,
                    Booking.Status.REJECTED,
                    Booking.Status.NO_SHOW,
                ]
            ),
        ),
        completed_revenue=Sum("total_price", filter=Q(status=Booking.Status.COMPLETED)),
    )

    bookings = (
        base_bookings.select_related("customer", "service", "slot")
        .order_by("-created_at")
    )

    # Apply tab status filter
    if status == "pending":
        bookings = bookings.filter(status=Booking.Status.PENDING)
    elif status == "confirmed":
        bookings = bookings.filter(status=Booking.Status.CONFIRMED)
    elif status == "completed":
        bookings = bookings.filter(status=Booking.Status.COMPLETED)
    elif status == "cancelled":
        bookings = bookings.filter(
            status__in=[
                Booking.Status.CANCELLED_BY_CUSTOMER,
                Booking.Status.CANCELLED_BY_VENDOR,
                Booking.Status.REJECTED,
                Booking.Status.NO_SHOW,
            ]
        )

    # Optional service & schedule timeframe filters
    service_filter = request.GET.get("service", "").strip()
    timeframe_filter = request.GET.get("timeframe", "").strip()
    now = timezone.now()

    if service_filter.isdigit():
        bookings = bookings.filter(service_id=int(service_filter))

    if timeframe_filter == "upcoming":
        bookings = bookings.filter(slot__start_at__gte=now)
    elif timeframe_filter == "past":
        bookings = bookings.filter(slot__start_at__lt=now)

    store_services = Service.objects.filter(store=store).order_by("name")

    context = {
        "store": store,
        "page_title": titles.get(status, "Bookings"),
        "status_filter": status,
        "bookings": bookings[:500],
        "counts": {
            "all": counts["all"] or 0,
            "pending": counts["pending"] or 0,
            "confirmed": counts["confirmed"] or 0,
            "completed": counts["completed"] or 0,
            "cancelled": counts["cancelled"] or 0,
            "completed_revenue": counts["completed_revenue"] or ZERO,
        },
        "store_services": store_services,
        "service_filter": service_filter,
        "timeframe_filter": timeframe_filter,
        "now": now,
    }
    return render(request, "shopkeeper/bookings/list.html", context)


@login_required
@require_POST
def booking_update_status(request, reference):
    """
    Executes valid vendor transitions on a Booking using its domain methods
    (approve, reject, cancel_by_vendor, complete, mark_no_show).
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    booking = get_object_or_404(
        Booking.objects.select_related("service", "slot"),
        service__store=store,
        reference=reference,
    )
    action = request.POST.get("action", "").strip()
    note = request.POST.get("note", "").strip()

    try:
        if action == "approve":
            booking.approve(note=note)
            messages.success(request, f"Booking {booking.reference} confirmed.")
        elif action == "reject":
            booking.reject(reason=note)
            messages.warning(request, f"Booking {booking.reference} rejected.")
        elif action == "cancel":
            booking.cancel_by_vendor(reason=note)
            messages.warning(request, f"Booking {booking.reference} cancelled.")
        elif action == "complete":
            booking.complete()
            messages.success(request, f"Booking {booking.reference} marked as completed.")
        elif action == "no_show":
            booking.mark_no_show()
            messages.info(request, f"Booking {booking.reference} marked as no-show.")
        else:
            messages.error(request, "Invalid booking action.")
    except ValidationError as exc:
        messages.error(request, exc.message)

    next_url = request.POST.get("next") or request.META.get("HTTP_REFERER")
    if next_url:
        return redirect(next_url)
    return redirect("shopkeeper:booking_list")


# --- SALES & CRM ---
@login_required
def sales_list(request):
    """
    Unified sales ledger combining completed Orders and completed Bookings,
    including a Chart.js comparison against the previous period and receipt downloads.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    business_mode = _resolve_business_mode(store)
    is_service_business = business_mode in ("service", "both")
    is_product_business = business_mode in ("product", "both")

    period = request.GET.get("period", "7d").strip().lower()
    type_filter = request.GET.get("type", "all").strip().lower()

    today = timezone.localdate()
    tz = timezone.get_current_timezone()

    def _day_start(d):
        return timezone.make_aware(datetime.combine(d, time.min), tz)

    tomorrow_start = _day_start(today + timedelta(days=1))

    # Determine current window, previous comparison window, and bucket granularity
    if period == "today":
        curr_start = _day_start(today)
        curr_end = tomorrow_start
        prev_start = _day_start(today - timedelta(days=1))
        prev_end = curr_start
        bucket_mode = "hour"
        num_buckets = 24
        curr_label = "Today"
        prev_label = "Yesterday"
    elif period == "30d":
        curr_start = _day_start(today - timedelta(days=29))
        curr_end = tomorrow_start
        prev_start = _day_start(today - timedelta(days=59))
        prev_end = curr_start
        bucket_mode = "day"
        num_buckets = 30
        curr_label = "Last 30 Days"
        prev_label = "Previous 30 Days"
    elif period == "month":
        first_of_month = today.replace(day=1)
        last_month_end_date = first_of_month - timedelta(days=1)
        last_month_start_date = last_month_end_date.replace(day=1)
        curr_start = _day_start(first_of_month)
        curr_end = tomorrow_start
        prev_start = _day_start(last_month_start_date)
        prev_end = curr_start
        bucket_mode = "dom"
        num_buckets = 31
        curr_label = today.strftime("%B %Y")
        prev_label = last_month_start_date.strftime("%B %Y")
    elif period == "all":
        curr_start = None
        curr_end = tomorrow_start
        prev_start = None
        prev_end = None
        bucket_mode = "month"
        num_buckets = 6
        curr_label = "Last 6 Months"
        prev_label = "Prior 6 Months"
    else:
        period = "7d"
        curr_start = _day_start(today - timedelta(days=6))
        curr_end = tomorrow_start
        prev_start = _day_start(today - timedelta(days=13))
        prev_end = curr_start
        bucket_mode = "day"
        num_buckets = 7
        curr_label = "Last 7 Days"
        prev_label = "Previous 7 Days"

    # Fetch base completed records (include rows where completed_at is NULL via updated_at / created_at)
    orders_all = Order.objects.none()
    bookings_all = Booking.objects.none()

    if is_product_business and type_filter in ("all", "order"):
        orders_all = (
            Order.objects.filter(store=store, status=Order.Status.COMPLETED)
            .select_related("customer")
            .prefetch_related("items", "items__product")
        )
        if prev_start:
            orders_all = orders_all.filter(
                Q(completed_at__gte=prev_start)
                | Q(completed_at__isnull=True, updated_at__gte=prev_start)
                | Q(completed_at__isnull=True, updated_at__isnull=True, created_at__gte=prev_start)
            )

    if is_service_business and type_filter in ("all", "booking"):
        bookings_all = Booking.objects.filter(
            service__store=store, status=Booking.Status.COMPLETED
        ).select_related("customer", "service", "slot")
        if prev_start:
            bookings_all = bookings_all.filter(
                Q(completed_at__gte=prev_start)
                | Q(completed_at__isnull=True, updated_at__gte=prev_start)
                | Q(completed_at__isnull=True, updated_at__isnull=True, created_at__gte=prev_start)
            )

    # Build comparison buckets
    curr_series = [ZERO] * num_buckets
    prev_series = [ZERO] * num_buckets

    if bucket_mode == "hour":
        chart_labels = [f"{h:02d}:00" for h in range(24)]
    elif bucket_mode == "day":
        chart_labels = [
            (today - timedelta(days=(num_buckets - 1 - i))).strftime("%b %d")
            for i in range(num_buckets)
        ]
    elif bucket_mode == "dom":
        chart_labels = [f"Day {d}" for d in range(1, 32)]
    else:
        chart_labels = []
        for offset in range(5, -1, -1):
            total_months = (today.year * 12 + (today.month - 1)) - offset
            y, m = divmod(total_months, 12)
            chart_labels.append(date(y, m + 1, 1).strftime("%b %Y"))

    def _add_to_series(dt, amount):
        if not dt:
            return
        local_dt = timezone.localtime(dt, tz)

        if bucket_mode == "hour":
            if curr_start <= dt < curr_end:
                curr_series[local_dt.hour] += amount
            elif prev_start <= dt < prev_end:
                prev_series[local_dt.hour] += amount

        elif bucket_mode == "day":
            if curr_start <= dt < curr_end:
                assert curr_start is not None
                idx = (local_dt.date() - curr_start.date()).days
                if 0 <= idx < num_buckets:
                    curr_series[idx] += amount
            elif prev_start <= dt < prev_end:
                assert prev_start is not None
                idx = (local_dt.date() - prev_start.date()).days
                if 0 <= idx < num_buckets:
                    prev_series[idx] += amount

        elif bucket_mode == "dom":
            idx = local_dt.day - 1
            if 0 <= idx < 31:
                if curr_start <= dt < curr_end:
                    curr_series[idx] += amount
                elif prev_start <= dt < prev_end:
                    prev_series[idx] += amount

        elif bucket_mode == "month":
            months_ago = (today.year - local_dt.year) * 12 + (today.month - local_dt.month)
            if 0 <= months_ago < 6:
                curr_series[5 - months_ago] += amount
            elif 6 <= months_ago < 12:
                prev_series[11 - months_ago] += amount

    sales = []
    product_revenue = ZERO
    service_revenue = ZERO
    previous_period_revenue = ZERO

    # Process Orders (uses order.total or falls back to item/product price)
    for order in orders_all:
        sale_date = order.completed_at or getattr(order, "updated_at", None) or order.created_at
        amount = _resolve_order_amount(order)
        _add_to_series(sale_date, amount)

        if prev_start and prev_start <= sale_date < prev_end:
            previous_period_revenue += amount
            continue

        if curr_start and not (curr_start <= sale_date < curr_end):
            continue

        product_revenue += amount
        customer_name = (
            order.customer_name
            or (order.customer.get_full_name() if order.customer else "")
            or "Guest Customer"
        )
        sales.append({
            "id": f"order-{order.id}",
            "pk": order.id,
            "reference": f"#{order.order_number}",
            "type": "Product Order",
            "type_key": "order",
            "customer_name": customer_name,
            "customer_phone": order.customer_phone,
            "customer_email": order.customer_email,
            "summary": f"{order.item_count} item(s) · {order.get_fulfilment_method_display()}",
            "payment_method": order.get_payment_method_display(),
            "payment_status": order.get_payment_status_display(),
            "is_paid": order.payment_status == Order.PaymentStatus.PAID,
            "amount": amount,
            "date": sale_date,
            "order": order,
            "booking": None,
        })

    # Process Bookings (uses booking.total_price or falls back to service.starting_price * seats)
    for booking in bookings_all:
        sale_date = booking.completed_at or getattr(booking, "updated_at", None) or booking.created_at
        amount = _resolve_booking_amount(booking)
        _add_to_series(sale_date, amount)

        if prev_start and prev_start <= sale_date < prev_end:
            previous_period_revenue += amount
            continue

        if curr_start and not (curr_start <= sale_date < curr_end):
            continue

        service_revenue += amount
        customer_name = booking.customer.get_full_name() or booking.customer.email
        sales.append({
            "id": f"booking-{booking.id}",  # type: ignore
            "pk": booking.id,  # type: ignore
            "reference": booking.reference,
            "type": "Service Booking",
            "type_key": "booking",
            "customer_name": customer_name,
            "customer_phone": booking.customer_phone,
            "customer_email": booking.customer.email,
            "summary": f"{booking.service.name} ({booking.seats} seat(s))",
            "payment_method": "Service Booking",
            "payment_status": "Completed",
            "is_paid": True,
            "amount": amount,
            "date": sale_date,
            "order": None,
            "booking": booking,
        })

    sales.sort(key=lambda s: s["date"], reverse=True)

    total_revenue = product_revenue + service_revenue
    if period == "all":
        previous_period_revenue = sum(prev_series, ZERO)
        comparison_current = sum(curr_series, ZERO)
        growth_pct = _pct_change(comparison_current, previous_period_revenue)  # type: ignore
    else:
        growth_pct = _pct_change(total_revenue, previous_period_revenue)  # type: ignore

    sales_count = len(sales)
    avg_sale = (total_revenue / sales_count) if sales_count else ZERO

    chart_payload = {
        "labels": chart_labels,
        "current_label": curr_label,
        "previous_label": prev_label,
        "current_data": [float(v) for v in curr_series],
        "previous_data": [float(v) for v in prev_series],
    }

    context = {
        "store": store,
        "page_title": "Sales Management",
        "business_mode": business_mode,
        "is_service_business": is_service_business,
        "is_product_business": is_product_business,
        "sales": sales,
        "period_filter": period,
        "type_filter": type_filter,
        "chart_payload_json": json.dumps(chart_payload),
        "curr_label": curr_label,
        "prev_label": prev_label,
        "stats": {
            "total_revenue": total_revenue,
            "previous_revenue": previous_period_revenue,
            "growth_pct": growth_pct,
            "product_revenue": product_revenue,
            "service_revenue": service_revenue,
            "sales_count": sales_count,
            "avg_sale": avg_sale,
        },
    }
    return render(request, "shopkeeper/sales/list.html", context)


@login_required
def sale_receipt(request, sale_type, pk):
    """
    Renders a printable receipt for a completed Order or Booking.
    Supports `?download=1` to download a standalone HTML receipt file,
    or `?print=1` to immediately trigger the browser Print / Save as PDF dialog.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    order = None
    booking = None

    if sale_type == "order":
        order = get_object_or_404(
            Order.objects.select_related("customer").prefetch_related("items"),
            store=store,
            pk=pk,
        )
        reference = order.order_number
        sale_date = order.completed_at or order.created_at
        customer_name = (
            order.customer_name
            or (order.customer.get_full_name() if order.customer else "")
            or "Guest Customer"
        )
        customer_phone = order.customer_phone
        customer_email = order.customer_email
        total_amount = order.total
    elif sale_type == "booking":
        booking = get_object_or_404(
            Booking.objects.select_related("customer", "service", "slot"),
            service__store=store,
            pk=pk,
        )
        reference = booking.reference
        sale_date = booking.completed_at or booking.slot.start_at
        customer_name = booking.customer.get_full_name() or booking.customer.email
        customer_phone = booking.customer_phone
        customer_email = booking.customer.email
        total_amount = booking.total_price
    else:
        return HttpResponse("Invalid receipt type.", status=400)

    context = {
        "store": store,
        "sale_type": sale_type,
        "reference": reference,
        "sale_date": sale_date,
        "customer_name": customer_name,
        "customer_phone": customer_phone,
        "customer_email": customer_email,
        "total_amount": total_amount,
        "order": order,
        "booking": booking,
        "auto_print": request.GET.get("print") == "1",
        "is_download": request.GET.get("download") == "1",
    }

    if request.GET.get("download") == "1":
        html_content = render_to_string("shopkeeper/sales/receipt.html", context, request=request)
        response = HttpResponse(html_content, content_type="text/html; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="Receipt-{reference}.html"'
        return response

    return render(request, "shopkeeper/sales/receipt.html", context)


@login_required
def customers_list(request):
    """
    Aggregates unique customers & clients across store Orders and Bookings,
    computing total completed spend, order/booking counts, and last activity.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    business_mode = _resolve_business_mode(store)
    is_service_business = business_mode in ("service", "both")
    is_product_business = business_mode in ("product", "both")

    page_title = (
        "Clients"
        if (is_service_business and not is_product_business)
        else "Customers"
    )

    directory = {}

    def _get_or_create_entry(key, full_name, email, phone, is_registered=False):
        if key not in directory:
            directory[key] = {
                "key": key,
                "full_name": full_name or "Guest Customer",
                "email": email or "",
                "phone": phone or "",
                "is_registered": is_registered,
                "order_count": 0,
                "booking_count": 0,
                "total_count": 0,
                "total_spent": ZERO,
                "last_activity": None,
            }
        else:
            entry = directory[key]
            if not entry["email"] and email:
                entry["email"] = email
            if not entry["phone"] and phone:
                entry["phone"] = phone
            if entry["full_name"] == "Guest Customer" and full_name:
                entry["full_name"] = full_name
        return directory[key]

    # 1. Aggregate from Orders (exclude rejected/cancelled from spend, count valid orders)
    if is_product_business:
        orders = (
            Order.objects.filter(store=store)
            .exclude(status__in=[Order.Status.CANCELLED, Order.Status.REJECTED])
            .select_related("customer")
        )
        for order in orders:
            if order.customer_id:
                key = f"user-{order.customer_id}"
                name = (
                    order.customer.get_full_name()
                    or order.customer_name
                    or order.customer.email
                )
                email = order.customer.email or order.customer_email
                is_reg = True
            else:
                identifier = (
                    order.customer_email.lower().strip()
                    or order.customer_phone.strip()
                    or order.customer_name.lower().strip()
                    or f"guest-order-{order.id}"
                )
                key = f"guest-{identifier}"
                name = order.customer_name or "Guest Customer"
                email = order.customer_email
                is_reg = False

            entry = _get_or_create_entry(
                key, name, email, order.customer_phone, is_registered=is_reg
            )
            entry["order_count"] += 1
            entry["total_count"] += 1
            if order.status == Order.Status.COMPLETED:
                entry["total_spent"] += order.total
            if not entry["last_activity"] or order.created_at > entry["last_activity"]:
                entry["last_activity"] = order.created_at

    # 2. Aggregate from Bookings
    if is_service_business:
        bookings = (
            Booking.objects.filter(service__store=store)
            .exclude(
                status__in=[
                    Booking.Status.REJECTED,
                    Booking.Status.CANCELLED_BY_CUSTOMER,
                    Booking.Status.CANCELLED_BY_VENDOR,
                ]
            )
            .select_related("customer")
        )
        for booking in bookings:
            key = f"user-{booking.customer_id}"
            name = booking.customer.get_full_name() or booking.customer.email
            entry = _get_or_create_entry(
                key,
                name,
                booking.customer.email,
                booking.customer_phone,
                is_registered=True,
            )
            entry["booking_count"] += 1
            entry["total_count"] += 1
            if booking.status == Booking.Status.COMPLETED:
                entry["total_spent"] += booking.total_price
            if not entry["last_activity"] or booking.created_at > entry["last_activity"]:
                entry["last_activity"] = booking.created_at

    customers = sorted(
        directory.values(),
        key=lambda c: (c["total_spent"], c["total_count"]),
        reverse=True,
    )

    repeat_customers = sum(1 for c in customers if c["total_count"] > 1)
    total_customer_spend = sum((c["total_spent"] for c in customers), ZERO)

    context = {
        "store": store,
        "page_title": page_title,
        "business_mode": business_mode,
        "is_service_business": is_service_business,
        "is_product_business": is_product_business,
        "customers": customers,
        "stats": {
            "total_customers": len(customers),
            "repeat_customers": repeat_customers,
            "total_customer_spend": total_customer_spend,
        },
    }
    return render(request, "shopkeeper/customers.html", context)

# --- MARKETING & PROMOTION ---
@login_required
def ad_campaigns(request):
    """List and filter all Advertisement campaigns for the vendor's store."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    qs = Advertisement.objects.filter(store=store).order_by("-created_at")

    status_filter = (request.GET.get("status") or "").strip()
    query = (request.GET.get("q") or "").strip()

    if status_filter in dict(Advertisement.Status.choices):
        qs = qs.filter(status=status_filter)
    if query:
        qs = qs.filter(Q(title__icontains=query) | Q(description__icontains=query))

    all_ads = Advertisement.objects.filter(store=store)
    totals = all_ads.aggregate(
        total_budget=Sum("budget"),
        total_clicks=Sum("clicks_count"),
        total_impressions=Sum("impressions_count"),
    )

    stats = {
        "total_count": all_ads.count(),
        "active_count": all_ads.filter(status=Advertisement.Status.ACTIVE, is_active=True).count(),
        "pending_count": all_ads.filter(status=Advertisement.Status.PENDING).count(),
        "total_budget": totals["total_budget"] or Decimal("0.00"),
    }

    return render(
        request,
        "shopkeeper/marketing/ad_campaigns.html",
        {
            "store": store,
            "ads": qs,
            "stats": stats,
            "status_choices": Advertisement.Status.choices,
            "filters": {"status": status_filter, "q": query},
        },
    )


@login_required
def ad_create(request):
    """Create a new Advertisement campaign (submitted with status=PENDING for admin approval)."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    if request.method == "POST":
        form = AdvertisementForm(request.POST, request.FILES)
        if form.is_valid():
            ad = form.save(commit=False)
            ad.user = request.user
            ad.store = store
            ad.status = Advertisement.Status.PENDING
            ad.save()
            messages.success(
                request,
                f"Campaign '{ad.title}' submitted for approval.",
            )
            return redirect("shopkeeper:ad_campaigns")
    else:
        form = AdvertisementForm(initial={"is_active": True})

    return render(
        request,
        "shopkeeper/marketing/ad_form.html",
        {
            "store": store,
            "form": form,
            "is_editing": False,
        },
    )


@login_required
def ad_edit(request, ad_id: int):
    """Edit an existing Advertisement campaign. Re-queues rejected/active content changes if needed."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    ad = get_object_or_404(Advertisement, pk=ad_id, store=store)

    if request.method == "POST":
        form = AdvertisementForm(request.POST, request.FILES, instance=ad)
        if form.is_valid():
            updated_ad = form.save(commit=False)
            if updated_ad.status == Advertisement.Status.REJECTED:
                updated_ad.status = Advertisement.Status.PENDING
            updated_ad.save()
            messages.success(request, f"Campaign '{updated_ad.title}' updated.")
            return redirect("shopkeeper:ad_campaigns")
    else:
        form = AdvertisementForm(instance=ad)

    return render(
        request,
        "shopkeeper/marketing/ad_form.html",
        {
            "store": store,
            "ad": ad,
            "form": form,
            "is_editing": True,
        },
    )


@login_required
@require_POST
def ad_toggle_active(request, ad_id: int):
    """Pause or resume an approved Advertisement campaign."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    ad = get_object_or_404(Advertisement, pk=ad_id, store=store)
    ad.is_active = not ad.is_active
    if ad.status == Advertisement.Status.ACTIVE and not ad.is_active:
        ad.status = Advertisement.Status.PAUSED
    elif ad.status == Advertisement.Status.PAUSED and ad.is_active:
        ad.status = Advertisement.Status.ACTIVE
    ad.save(update_fields=["is_active", "status", "updated_at"])

    state = "resumed" if ad.is_active else "paused"
    messages.info(request, f"Campaign '{ad.title}' {state}.")
    return redirect("shopkeeper:ad_campaigns")


@login_required
@require_POST
def ad_delete(request, ad_id: int):
    """Delete an Advertisement campaign belonging to the vendor's store."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    ad = get_object_or_404(Advertisement, pk=ad_id, store=store)
    title = ad.title
    ad.delete()
    messages.success(request, f"Deleted campaign '{title}'.")
    return redirect("shopkeeper:ad_campaigns")


@login_required
def ad_performance(request):
    """Impressions, clicks, CTR, and budget efficiency across the store's advertisements."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    ads = list(Advertisement.objects.filter(store=store).order_by("-clicks_count", "-impressions_count"))

    total_impressions = 0
    total_clicks = 0
    total_budget = Decimal("0.00")

    for ad in ads:
        total_impressions += ad.impressions_count
        total_clicks += ad.clicks_count
        total_budget += ad.budget
        ad.ctr = round((ad.clicks_count / ad.impressions_count) * 100, 2) if ad.impressions_count > 0 else 0.0  # type: ignore

    overall_ctr = round((total_clicks / total_impressions) * 100, 2) if total_impressions > 0 else 0.0

    return render(
        request,
        "shopkeeper/marketing/ad_performance.html",
        {
            "store": store,
            "ads": ads,
            "summary": {
                "total_impressions": total_impressions,
                "total_clicks": total_clicks,
                "overall_ctr": overall_ctr,
                "total_budget": total_budget,
            },
        },
    )


@login_required
def ad_approvals(request):
    """Track moderation status (Pending, Approved/Active, Rejected) for submitted advertisements."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    all_ads = Advertisement.objects.filter(store=store).order_by("-updated_at")
    pending_ads = all_ads.filter(status=Advertisement.Status.PENDING)
    rejected_ads = all_ads.filter(status=Advertisement.Status.REJECTED)
    approved_ads = all_ads.filter(
        status__in=[Advertisement.Status.ACTIVE, Advertisement.Status.PAUSED, Advertisement.Status.EXPIRED]
    )

    return render(
        request,
        "shopkeeper/marketing/ad_approvals.html",
        {
            "store": store,
            "pending_ads": pending_ads,
            "rejected_ads": rejected_ads,
            "approved_ads": approved_ads,
        },
    )


# --- MARKETING & PROMOTION: ANNOUNCEMENTS ---
@login_required
def announcements(request):
    """
    View both:
    1. Store-specific announcements managed by this vendor (`store=store`)
    2. Active platform-wide announcements from administrators (`store__isnull=True`)
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    now = timezone.now()
    store_announcements = Announcement.objects.filter(store=store).order_by("-created_at")
    platform_announcements = (
        Announcement.objects.filter(store__isnull=True, is_active=True)
        .filter(Q(start_date__isnull=True) | Q(start_date__lte=now))
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=now))
        .order_by("-created_at")
    )

    return render(
        request,
        "shopkeeper/marketing/announcements.html",
        {
            "store": store,
            "store_announcements": store_announcements,
            "platform_announcements": platform_announcements,
        },
    )


@login_required
def announcement_create(request):
    """Publish a store announcement (`store=store`)."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    if request.method == "POST":
        form = AnnouncementForm(request.POST, request.FILES)
        if form.is_valid():
            ann = form.save(commit=False)
            ann.user = request.user
            ann.store = store
            ann.save()
            messages.success(request, f"Announcement '{ann.title}' published.")
            return redirect("shopkeeper:announcements")
    else:
        form = AnnouncementForm(initial={"is_active": True})

    return render(
        request,
        "shopkeeper/marketing/announcement_form.html",
        {
            "store": store,
            "form": form,
            "is_editing": False,
        },
    )


@login_required
def announcement_edit(request, announcement_id: int):
    """Edit an announcement belonging to the vendor's store."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    ann = get_object_or_404(Announcement, pk=announcement_id, store=store)

    if request.method == "POST":
        form = AnnouncementForm(request.POST, request.FILES, instance=ann)
        if form.is_valid():
            form.save()
            messages.success(request, f"Updated announcement '{ann.title}'.")
            return redirect("shopkeeper:announcements")
    else:
        form = AnnouncementForm(instance=ann)

    return render(
        request,
        "shopkeeper/marketing/announcement_form.html",
        {
            "store": store,
            "announcement": ann,
            "form": form,
            "is_editing": True,
        },
    )


@login_required
@require_POST
def announcement_toggle(request, announcement_id: int):
    """Activate or hide a store announcement."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    ann = get_object_or_404(Announcement, pk=announcement_id, store=store)
    ann.is_active = not ann.is_active
    ann.save(update_fields=["is_active", "updated_at"])

    state = "visible" if ann.is_active else "hidden"
    messages.info(request, f"Announcement '{ann.title}' is now {state}.")
    return redirect("shopkeeper:announcements")


@login_required
@require_POST
def announcement_delete(request, announcement_id: int):
    """Delete a store announcement."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response or store is None:
        return redirect_response or redirect("shopkeeper:store_profile")

    ann = get_object_or_404(Announcement, pk=announcement_id, store=store)
    title = ann.title
    ann.delete()
    messages.success(request, f"Deleted announcement '{title}'.")
    return redirect("shopkeeper:announcements")


# --- FINANCIAL MANAGEMENT ---
def _compute_earnings_data(store):
    """
    Computes Available Balance, Pending Clearance,
    and the unified transaction ledger for a store.
    """
    is_service = getattr(getattr(store, "business_type", None), "store_type", "products") == "services"

    if is_service:
        base_qs = (
            Booking.objects.filter(service__store=store)
            .select_related("service", "customer", "payout_item")
            .order_by("-created_at")
        )
        # Completed bookings not yet paid out -> Available Balance
        available_qs = base_qs.filter(status="completed").filter(
            payout_item__isnull=True
        )
        # Confirmed / active bookings not yet completed -> Pending Clearance
        pending_qs = base_qs.filter(status__in=["pending", "confirmed", "in_progress"])

        available_balance = available_qs.aggregate(total=Sum("total_price"))["total"] or Decimal("0.00")
        pending_clearance = pending_qs.aggregate(total=Sum("total_price"))["total"] or Decimal("0.00")

        ledger = []
        for b in base_qs.exclude(status="cancelled")[:100]:
            if b.status == "completed":
                payout_state = "Available"
            else:
                payout_state = "Pending Clearance"

            ledger.append(
                {
                    "reference": b.reference or f"BKG-{b.id}", # type: ignore
                    "date": b.created_at,
                    "description": getattr(b.service, "name", "Service Booking"),
                    "customer": getattr(b.customer, "get_full_name", lambda: "")()
                    or getattr(b.customer, "email", "Customer"),
                    "gross_amount": b.total_price or Decimal("0.00"),
                    "net_amount": getattr(getattr(b, "payout_item", None), "net_amount", None)
                    or b.total_price
                    or Decimal("0.00"),
                    "order_status": b.get_status_display() if hasattr(b, "get_status_display") else b.status,
                    "payout_state": payout_state,
                }
            )
    else:
        base_qs = (
            Order.objects.filter(store=store)
            .select_related("customer", "payout_item")
            .order_by("-created_at")
        )
        available_qs = base_qs.filter(status="completed", payout_item__isnull=True)
        pending_qs = base_qs.filter(
            status__in=["pending", "confirmed", "processing", "shipped"]
        )

        available_balance = available_qs.aggregate(total=Sum("total"))["total"] or Decimal("0.00")
        pending_clearance = pending_qs.aggregate(total=Sum("total"))["total"] or Decimal("0.00")
        

        ledger = []
        for o in base_qs.exclude(status="cancelled")[:100]:
            if o.status == "completed":
                payout_state = "Available"
            else:
                payout_state = "Pending Clearance"

            ledger.append(
                {
                    "reference": o.order_number or f"ORD-{o.id}",
                    "date": o.created_at,
                    "description": f"Order #{o.order_number or o.id}",
                    "customer": o.customer_name
                    or getattr(o.customer, "email", "Customer"),
                    "gross_amount": o.total or Decimal("0.00"),
                    "net_amount": getattr(getattr(o, "payout_item", None), "net_amount", None)
                    or o.total
                    or Decimal("0.00"),
                    "order_status": o.get_status_display() if hasattr(o, "get_status_display") else o.status,
                    "payout_state": payout_state,
                }
            )

    return {
        "is_service": is_service,
        "available_balance": available_balance,
        "pending_clearance": pending_clearance,
        "lifetime_earnings": available_balance + pending_clearance,
        "ledger": ledger,
    }


@login_required
def earnings_overview(request):
    store = _get_seller_store(request)
    data = _compute_earnings_data(store)

    # Optional filter tab (?filter=all|available|pending)
    status_filter = request.GET.get("filter", "all")
    ledger = data["ledger"]
    if status_filter == "available":
        ledger = [row for row in ledger if row["payout_state"] == "Available"]
    elif status_filter == "pending":
        ledger = [row for row in ledger if row["payout_state"] == "Pending Clearance"]

    return render(
        request,
        "shopkeeper/finance/earnings.html",
        {
            "page_title": "Earnings & Payouts",
            "store": store,
            "status_filter": status_filter,
            "ledger": ledger,
            **{k: v for k, v in data.items() if k != "ledger"},
        },
    )


@login_required
def download_earnings_report(request):
    store = _get_seller_store(request)
    data = _compute_earnings_data(store)

    status_filter = request.GET.get("filter", "all")
    ledger = data["ledger"]
    if status_filter == "available":
        ledger = [row for row in ledger if row["payout_state"] == "Available"]
    elif status_filter == "pending":
        ledger = [row for row in ledger if row["payout_state"] == "Pending Clearance"]

    today_str = timezone.now().strftime("%Y-%m-%d")
    filename = f"{store.slug if hasattr(store, 'slug') else 'store'}-earnings-{today_str}.csv"

    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'

    writer = csv.writer(response)
    # Summary Header
    writer.writerow(["Store", store.name])
    writer.writerow(["Generated On", timezone.now().strftime("%Y-%m-%d %H:%M")])
    writer.writerow(["Available Balance", f"{data['available_balance']:.2f}"])
    writer.writerow(["Pending Clearance", f"{data['pending_clearance']:.2f}"])
    writer.writerow([])

    # Ledger Rows
    writer.writerow(
        [
            "Reference",
            "Date",
            "Item / Service",
            "Customer",
            "Transaction Status",
            "Payout Status",
            "Gross Amount",
            "Net Payout",
        ]
    )
    for row in ledger:
        writer.writerow(
            [
                row["reference"],
                row["date"].strftime("%Y-%m-%d %H:%M") if row["date"] else "",
                row["description"],
                row["customer"],
                row["order_status"],
                row["payout_state"],
                f"{row['gross_amount']:.2f}",
                f"{row['net_amount']:.2f}",
            ]
        )

    return response

def _require_vendor(request):
    """
    Ensure the authenticated user is a vendor (or staff).
    Returns (store, redirect_response).
    """
    user = request.user
    role = getattr(user, "role", None)

    if role == "customer" and not user.is_staff:
        return None, redirect("core:home")

    store = _get_seller_store(request)
    if store is None and role != "vendor" and not user.is_staff:
        raise PermissionDenied("This page is restricted to vendor accounts.")

    return store, None


def _get_user_activity_counts(user):
    """
    Count orders and bookings placed by the current logged-in user (as a buyer/client).
    """
    order_fields = {f.name for f in Order._meta.get_fields()}
    if "customer" in order_fields:
        user_orders_count = Order.objects.filter(customer=user).count()
    elif "user" in order_fields:
        user_orders_count = Order.objects.filter(user=user).count()
    else:
        user_orders_count = Order.objects.filter(customer_email__iexact=user.email).count()

    booking_fields = {f.name for f in Booking._meta.get_fields()}
    if "customer" in booking_fields:
        user_bookings_count = Booking.objects.filter(customer=user).count()
    elif "user" in booking_fields:
        user_bookings_count = Booking.objects.filter(user=user).count()
    else:
        user_bookings_count = 0

    return {
        "user_orders_count": user_orders_count,
        "user_bookings_count": user_bookings_count,
        "user_total_activity_count": user_orders_count + user_bookings_count,
    }

def _get_payout_model():
    """
    Resolve the Payout model dynamically via Order.payout_item -> payout.
    """
    payout_item_rel = Order._meta.get_field("payout_item").related_model
    assert payout_item_rel is not None
    payout_field = payout_item_rel._meta.get_field("payout")
    return payout_field.related_model, payout_item_rel


@login_required
def payout_history(request):
    store, redirect_response = _require_vendor(request)
    if redirect_response:
        return redirect_response

    PayoutModel, _ = _get_payout_model()
    assert PayoutModel is not None

    payout_fields = {f.name for f in PayoutModel._meta.get_fields()}
    status_filter = request.GET.get("status", "all")

    # Query payouts belonging to this store
    if "store" in payout_fields:
        base_qs = PayoutModel.objects.filter(store=store)
    else:
        base_qs = PayoutModel.objects.filter(
            Q(items__order__store=store) | Q(items__booking__service__store=store)
        ).distinct()

    qs = base_qs
    if status_filter != "all" and "status" in payout_fields:
        qs = qs.filter(status=status_filter)

    qs = qs.annotate(item_count=Count("items", distinct=True)).order_by("-created_at")

    # Match actual Payout model fields: net_payout, gross_sales, etc.
    amount_field = next(
        (
            f
            for f in ("net_payout", "net_amount", "amount", "total_amount", "gross_sales", "total")
            if f in payout_fields
        ),
        None,
    )
    total_paid = Decimal("0.00")
    total_processing = Decimal("0.00")

    if amount_field:
        agg = base_qs.aggregate(
            paid=Sum(amount_field, filter=Q(status__in=["paid", "completed", "disbursed"])),
            processing=Sum(amount_field, filter=Q(status__in=["pending", "processing"])),
        )
        total_paid = agg["paid"] or Decimal("0.00")
        total_processing = agg["processing"] or Decimal("0.00")

    # Calculate unsettled completed earnings (transactions not yet attached to a PayoutItem)
    unsettled_orders = (
        Order.objects.filter(
            store=store,
            status=Order.Status.COMPLETED,
            payout_item__isnull=True,
        )
        .prefetch_related("items", "items__product")
    )
    unsettled_bookings = (
        Booking.objects.filter(
            service__store=store,
            status=Booking.Status.COMPLETED,
            payout_item__isnull=True,
        )
        .select_related("service")
    )

    unsettled_amount = sum((_resolve_order_amount(o) for o in unsettled_orders), Decimal("0.00")) + sum(
        (_resolve_booking_amount(b) for b in unsettled_bookings), Decimal("0.00")
    )
    unsettled_count = unsettled_orders.count() + unsettled_bookings.count()

    payout_rows = []
    for p in qs:
        display_id = getattr(p, "reference", None) or f"#{p.id}"  # type: ignore
        raw_amount = getattr(p, amount_field, Decimal("0.00")) if amount_field else Decimal("0.00")
        gross_sales = getattr(p, "gross_sales", None)
        commission_amount = getattr(p, "commission_amount", Decimal("0.00")) or Decimal("0.00")
        sub_fee = getattr(p, "subscription_fee_deducted", Decimal("0.00")) or Decimal("0.00")
        total_deductions = commission_amount + sub_fee

        method_display = (
            p.get_payment_method_display()  # type: ignore
            if hasattr(p, "get_payment_method_display")
            else getattr(p, "payment_method", None) or "Bank Transfer"
        )
        status_val = getattr(p, "status", "completed")
        status_display = (
            p.get_status_display() if hasattr(p, "get_status_display") else status_val.title()  # type: ignore
        )

        payout_rows.append(
            {
                "id": p.id,  # type: ignore
                "display_id": display_id,
                "transaction_reference": getattr(p, "transaction_reference", None),
                "period_start": getattr(p, "period_start", None),
                "period_end": getattr(p, "period_end", None),
                "method": method_display,
                "gross_sales": gross_sales,
                "total_deductions": total_deductions,
                "amount": raw_amount or Decimal("0.00"),
                "status": status_val,
                "status_display": status_display,
                "item_count": getattr(p, "item_count", 0),
                "created_at": getattr(p, "created_at", None),
                "paid_at": getattr(p, "paid_at", None),
            }
        )

    currency = getattr(store, "currency", "") or ("RWF" if getattr(store, "country", "") == "RW" else "MUR")
    activity_counts = _get_user_activity_counts(request.user)

    return render(
        request,
        "shopkeeper/finance/payouts.html",
        {
            "page_title": "Payout History",
            "store": store,
            "currency": currency,
            "payouts": payout_rows,
            "status_filter": status_filter,
            "total_paid": total_paid,
            "total_processing": total_processing,
            "unsettled_amount": unsettled_amount,
            "unsettled_count": unsettled_count,
            **activity_counts,
        },
    )


@login_required
def download_payout_statement(request, payout_id):
    store, redirect_response = _require_vendor(request)
    if redirect_response:
        return redirect_response

    PayoutModel, PayoutItemModel = _get_payout_model()
    assert PayoutModel is not None
    payout_fields = {f.name for f in PayoutModel._meta.get_fields()}

    if "store" in payout_fields:
        payout = get_object_or_404(PayoutModel, pk=payout_id, store=store)
    else:
        payout = get_object_or_404(
            PayoutModel.objects.filter(
                Q(items__order__store=store) | Q(items__booking__service__store=store)
            ).distinct(),
            pk=payout_id,
        )

    items = PayoutItemModel.objects.filter(payout=payout).select_related("order", "booking")
    activity_counts = _get_user_activity_counts(request.user)

    ref = getattr(payout, "reference", None) or f"payout-{payout.id}"  # type: ignore
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{ref}-statement.csv"'

    writer = csv.writer(response)
    assert store is not None
    writer.writerow(["Store", store.name])
    writer.writerow(["Payout Reference", ref])
    writer.writerow(["Period Start", getattr(payout, "period_start", "") or ""])
    writer.writerow(["Period End", getattr(payout, "period_end", "") or ""])
    writer.writerow(["Date", payout.created_at.strftime("%Y-%m-%d %H:%M") if getattr(payout, "created_at", None) else ""])  # type: ignore
    writer.writerow(["Status", payout.get_status_display() if hasattr(payout, "get_status_display") else getattr(payout, "status", "")])  # type: ignore
    writer.writerow(["Gross Sales", f"{getattr(payout, 'gross_sales', Decimal('0.00')):.2f}"])
    writer.writerow(["Commission Deducted", f"{getattr(payout, 'commission_amount', Decimal('0.00')):.2f}"])
    writer.writerow(["Subscription Fee Deducted", f"{getattr(payout, 'subscription_fee_deducted', Decimal('0.00')):.2f}"])
    writer.writerow(["Net Payout", f"{getattr(payout, 'net_payout', Decimal('0.00')):.2f}"])
    writer.writerow(["User Orders Placed", activity_counts["user_orders_count"]])
    writer.writerow(["User Bookings Placed", activity_counts["user_bookings_count"]])
    writer.writerow([])
    writer.writerow(["Type", "Reference", "Gross Amount", "Commission Rate", "Commission Amount", "Waived", "Net Payout"])

    for item in items:
        if getattr(item, "order_id", None):
            item_type = "Order"
            item_ref = item.order.order_number or f"ORD-{item.order.id}"  # type: ignore
            gross = getattr(item, "gross_amount", None) or _resolve_order_amount(item.order)  # type: ignore
        elif getattr(item, "booking_id", None):
            item_type = "Booking"
            item_ref = item.booking.reference or f"BKG-{item.booking.id}"  # type: ignore
            gross = getattr(item, "gross_amount", None) or _resolve_booking_amount(item.booking)  # type: ignore
        else:
            item_type = "Adjustment"
            item_ref = f"ITEM-{item.id}"  # type: ignore
            gross = getattr(item, "gross_amount", Decimal("0.00"))

        rate = getattr(item, "commission_rate", Decimal("0.00")) or Decimal("0.00")
        fee = Decimal("0.00") if getattr(item, "is_waived", False) else (getattr(item, "commission_amount", None) or Decimal("0.00"))
        net = gross - fee

        writer.writerow([
            item_type,
            item_ref,
            f"{gross:.2f}",
            f"{rate:.2f}%",
            f"{fee:.2f}",
            "Yes" if getattr(item, "is_waived", False) else "No",
            f"{net:.2f}",
        ])

    return response


def _get_currency_context(store):
    currency = (getattr(store, "currency", None) or "MUR").upper()
    is_frw = currency == "FRW"
    multiplier = Decimal("30") if is_frw else Decimal("1")
    return currency, is_frw, multiplier


def _convert_amount(amount, multiplier, is_frw=False):
    val = (amount or Decimal("0.00")) * multiplier
    if is_frw:
        return val.quantize(Decimal("1"))
    return val.quantize(Decimal("0.01"))


def _build_store_ledger(store, subscription=None):
    """
    Builds a unified ledger of subscription fees and platform commissions,
    converting amounts by *30 if store.currency == 'FRW'.
    """
    is_service = getattr(store, "business_type", "products") == "service"
    currency, is_frw, multiplier = _get_currency_context(store)
    entries = []

    if is_service:
        qs = (
            Booking.objects.filter(service__store=store, status="completed")
            .select_related("service", "payout_item")
            .order_by("-created_at")[:100]
        )
        for b in qs:
            raw_gross = b.total_price or Decimal("0.00")
            rate = (
                subscription.get_rate_for_timestamp(b.created_at)
                if subscription
                else Decimal("10.00")
            )
            raw_fee = getattr(getattr(b, "payout_item", None), "commission_amount", None)
            if raw_fee is None:
                raw_fee = (raw_gross * rate / Decimal("100.00")).quantize(Decimal("0.01"))

            gross = _convert_amount(raw_gross, multiplier, is_frw)
            fee = _convert_amount(raw_fee, multiplier, is_frw)

            entries.append(
                {
                    "id": b.id,
                    "reference": b.reference or f"BKG-{b.id}",
                    "description": f"Commission ({rate}%) — {getattr(b.service, 'name', 'Booking')}",
                    "entry_type": "Commission Fee",
                    "category": "commission",
                    "gross_amount": gross,
                    "rate": rate,
                    "amount": fee,
                    "status": "Waived (Trial/Grace)" if raw_fee == Decimal("0.00") else "Charged",
                    "created_at": b.created_at,
                }
            )
    else:
        qs = (
            Order.objects.filter(store=store, status="completed")
            .select_related("payout_item")
            .order_by("-created_at")[:100]
        )
        for o in qs:
            raw_gross = o.total or Decimal("0.00")
            rate = (
                subscription.get_rate_for_timestamp(o.created_at)
                if subscription
                else Decimal("10.00")
            )
            raw_fee = getattr(getattr(o, "payout_item", None), "commission_amount", None)
            if raw_fee is None:
                raw_fee = (raw_gross * rate / Decimal("100.00")).quantize(Decimal("0.01"))

            gross = _convert_amount(raw_gross, multiplier, is_frw)
            fee = _convert_amount(raw_fee, multiplier, is_frw)

            entries.append(
                {
                    "id": o.id,
                    "reference": o.order_number or f"ORD-{o.id}",
                    "description": f"Commission ({rate}%) — Order #{o.order_number or o.id}",
                    "entry_type": "Commission Fee",
                    "category": "commission",
                    "gross_amount": gross,
                    "rate": rate,
                    "amount": fee,
                    "status": "Waived (Trial/Grace)" if raw_fee == Decimal("0.00") else "Charged",
                    "created_at": o.created_at,
                }
            )

    # Recurring base subscription fee for current period
    if subscription and subscription.plan.monthly_base_fee > Decimal("0.00"):
        is_waived = subscription.is_commission_waived(subscription.current_period_start)
        raw_base = subscription.plan.monthly_base_fee
        gross_base = _convert_amount(raw_base, multiplier, is_frw)
        billed_base = Decimal("0") if is_waived else gross_base

        entries.insert(
            0,
            {
                "id": f"sub-{subscription.id}",
                "reference": f"SUB-{subscription.current_period_start.strftime('%Y%m')}-{store.id}",
                "description": f"Monthly Base Fee — {subscription.plan.name}",
                "entry_type": "Subscription Fee",
                "category": "subscription",
                "gross_amount": gross_base,
                "rate": Decimal("0.00"),
                "amount": billed_base,
                "status": "Waived (Trial/Grace)" if is_waived else "Billed",
                "created_at": subscription.current_period_start,
            },
        )

    entries.sort(key=lambda x: x["created_at"], reverse=True)
    return entries


@login_required
def available_plans(request):
    store = _get_seller_store(request)
    currency, is_frw, multiplier = _get_currency_context(store)
    plans_qs = CommissionPlan.objects.filter(is_active=True).order_by(
        "commission_rate", "monthly_base_fee"
    )
    subscription = StoreSubscription.objects.filter(store=store).select_related("plan").first()

    if request.method == "POST":
        plan_id = request.POST.get("plan_id")
        selected_plan = get_object_or_404(CommissionPlan, pk=plan_id, is_active=True)
        now = timezone.now()

        if subscription:
            if subscription.plan_id == selected_plan.id and subscription.status in ( # type: ignore
                StoreSubscription.Status.ACTIVE,
                StoreSubscription.Status.TRIAL,
                StoreSubscription.Status.GRACE,
            ):
                messages.info(request, f"You are already subscribed to {selected_plan.name}.")
                return redirect(reverse("shopkeeper:my_subscription"))

            subscription.plan = selected_plan
            subscription.custom_commission_rate = None
            if subscription.status in (
                StoreSubscription.Status.CANCELLED,
                StoreSubscription.Status.SUSPENDED,
            ):
                subscription.status = StoreSubscription.Status.ACTIVE
                subscription.current_period_start = now
                subscription.current_period_end = now + timedelta(days=30)
            subscription.auto_renew = True
            subscription.save()
            messages.success(request, f"Your store plan has been updated to {selected_plan.name}.")
        else:
            trial_days = selected_plan.default_trial_days
            trial_end = now + timedelta(days=trial_days) if trial_days > 0 else None
            StoreSubscription.objects.create(
                store=store,
                plan=selected_plan,
                status=(
                    StoreSubscription.Status.TRIAL
                    if trial_days > 0
                    else StoreSubscription.Status.ACTIVE
                ),
                current_period_start=now,
                current_period_end=trial_end or (now + timedelta(days=30)),
                trial_ends_at=trial_end,
                auto_renew=True,
            )
            messages.success(request, f"Subscribed to {selected_plan.name}!")

        return redirect(reverse("shopkeeper:my_subscription"))

    plans = []
    for p in plans_qs:
        plans.append(
            {
                "id": p.id, # type: ignore
                "name": p.name,
                "description": p.description,
                "commission_rate": p.commission_rate,
                "converted_base_fee": _convert_amount(p.monthly_base_fee, multiplier, is_frw),
                "default_trial_days": p.default_trial_days,
            }
        )

    return render(
        request,
        "shopkeeper/subscriptions/plans.html",
        {
            "page_title": "Subscription & Commission Plans",
            "store": store,
            "currency": currency,
            "is_frw": is_frw,
            "plans": plans,
            "subscription": subscription,
        },
    )


@login_required
def my_subscription(request):
    store = _get_seller_store(request)
    currency, is_frw, multiplier = _get_currency_context(store)
    subscription = StoreSubscription.objects.filter(store=store).select_related("plan").first()

    if request.method == "POST" and subscription:
        action = request.POST.get("action")
        if action == "toggle_autorenew":
            subscription.auto_renew = not subscription.auto_renew
            subscription.save(update_fields=["auto_renew", "updated_at"])
            state_label = "enabled" if subscription.auto_renew else "disabled"
            messages.success(request, f"Auto-renewal has been {state_label}.")
        elif action == "cancel":
            subscription.status = StoreSubscription.Status.CANCELLED
            subscription.auto_renew = False
            subscription.save(update_fields=["status", "auto_renew", "updated_at"])
            messages.warning(
                request,
                "Your subscription has been cancelled. Access continues until the current period ends.",
            )
        return redirect(reverse("shopkeeper:my_subscription"))

    now = timezone.now()
    in_trial = bool(subscription and subscription.trial_ends_at and now <= subscription.trial_ends_at)
    in_grace = bool(
        subscription and subscription.grace_period_ends_at and now <= subscription.grace_period_ends_at
    )
    converted_base_fee = (
        _convert_amount(subscription.plan.monthly_base_fee, multiplier, is_frw)
        if subscription
        else Decimal("0.00")
    )

    return render(
        request,
        "shopkeeper/subscriptions/my_plan.html",
        {
            "page_title": "My Subscription Plan",
            "store": store,
            "currency": currency,
            "is_frw": is_frw,
            "subscription": subscription,
            "converted_base_fee": converted_base_fee,
            "in_trial": in_trial,
            "in_grace": in_grace,
        },
    )


@login_required
def invoices_list(request):
    store = _get_seller_store(request)
    currency, is_frw, _ = _get_currency_context(store)
    subscription = StoreSubscription.objects.filter(store=store).select_related("plan").first()
    transactions = _build_store_ledger(store, subscription)

    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = (
            f'attachment; filename="{store.name}-invoices-{timezone.now().strftime("%Y-%m-%d")}.csv"'
        )
        writer = csv.writer(response)
        writer.writerow(["Txn ID", "Description", "Type", "Status", f"Amount ({currency})", "Date"])
        amt_fmt = "{:.0f}" if is_frw else "{:.2f}"
        for txn in transactions:
            writer.writerow(
                [
                    txn["reference"],
                    txn["description"],
                    txn["entry_type"],
                    txn["status"],
                    amt_fmt.format(txn["amount"]),
                    txn["created_at"].strftime("%Y-%m-%d %H:%M"),
                ]
            )
        return response

    total_invoiced = sum((t["amount"] for t in transactions), Decimal("0"))

    return render(
        request,
        "shopkeeper/subscriptions/invoices.html",
        {
            "page_title": "Invoices & Fee Statements",
            "store": store,
            "currency": currency,
            "is_frw": is_frw,
            "subscription": subscription,
            "transactions": transactions,
            "total_invoiced": total_invoiced,
        },
    )



@login_required
def billing_history(request):
    store = _get_seller_store(request)
    currency, is_frw, multiplier = _get_currency_context(store)
    subscription = StoreSubscription.objects.filter(store=store).select_related("plan").first()
    all_transactions = _build_store_ledger(store, subscription)

    entry_filter = request.GET.get("type", "all")
    if entry_filter == "commission":
        transactions = [t for t in all_transactions if t["category"] == "commission"]
    elif entry_filter == "subscription":
        transactions = [t for t in all_transactions if t["category"] == "subscription"]
    else:
        transactions = all_transactions

    total_fees_charged = sum((t["amount"] for t in all_transactions), Decimal("0"))
    total_gross_sales = sum(
        (t["gross_amount"] for t in all_transactions if t["category"] == "commission"),
        Decimal("0"),
    )
    converted_base_fee = (
        _convert_amount(subscription.plan.monthly_base_fee, multiplier, is_frw)
        if subscription
        else Decimal("0")
    )

    return render(
        request,
        "shopkeeper/subscriptions/billing.html",
        {
            "page_title": "Billing & Commission Ledger",
            "store": store,
            "currency": currency,
            "is_frw": is_frw,
            "subscription": subscription,
            "converted_base_fee": converted_base_fee,
            "transactions": transactions,
            "entry_filter": entry_filter,
            "total_fees_charged": total_fees_charged,
            "total_gross_sales": total_gross_sales,
        },
    )

@login_required
def transactions_list(request):
    """
    Unified financial ledger (credits and debits) across paid/refunded orders,
    completed bookings, and platform payouts/fees, with CSV export and DataTables.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    business_mode = _resolve_business_mode(store)
    is_service_business = business_mode in ("service", "both")
    is_product_business = business_mode in ("product", "both")

    entry_filter = request.GET.get("entry", "all").strip().lower()
    method_filter = request.GET.get("method", "all").strip().lower()

    transactions = []
    total_credits = ZERO
    total_debits = ZERO

    # 1. Product Orders (Paid = Credit, Refunded = Debit)
    if is_product_business:
        orders_qs = Order.objects.filter(
            store=store,
            payment_status__in=[Order.PaymentStatus.PAID, Order.PaymentStatus.REFUNDED],
        ).select_related("customer")

        for order in orders_qs:
            customer_label = (
                order.customer_name
                or (order.customer.get_full_name() if order.customer else "")
                or "Guest Customer"
            )
            txn_ref = order.payment_reference or f"TXN-{order.order_number}"
            txn_date = order.completed_at or order.updated_at or order.created_at

            if order.payment_status == Order.PaymentStatus.PAID:
                total_credits += order.total
                transactions.append({
                    "reference": txn_ref,
                    "source_ref": f"#{order.order_number}",
                    "description": f"Order payment from {customer_label}",
                    "entry_type": "Credit",
                    "is_credit": True,
                    "category": "Order Payment",
                    "payment_method": order.get_payment_method_display(),
                    "method_key": order.payment_method,
                    "amount": order.total,
                    "created_at": txn_date,
                })
            elif order.payment_status == Order.PaymentStatus.REFUNDED:
                total_debits += order.total
                transactions.append({
                    "reference": f"RFD-{order.order_number}",
                    "source_ref": f"#{order.order_number}",
                    "description": f"Refund issued to {customer_label}",
                    "entry_type": "Debit",
                    "is_credit": False,
                    "category": "Order Refund",
                    "payment_method": order.get_payment_method_display(),
                    "method_key": order.payment_method,
                    "amount": order.total,
                    "created_at": order.cancelled_at or txn_date,
                })

    # 2. Service Bookings (Completed = Credit)
    if is_service_business:
        bookings_qs = Booking.objects.filter(
            service__store=store,
            status=Booking.Status.COMPLETED,
        ).select_related("customer", "service", "slot")

        for booking in bookings_qs:
            client_label = booking.customer.get_full_name() or booking.customer.email
            txn_date = booking.completed_at or booking.slot.start_at
            total_credits += booking.total_price
            transactions.append({
                "reference": f"TXN-{booking.reference}",
                "source_ref": booking.reference,
                "description": f"Booking payment — {booking.service.name} ({client_label})",
                "entry_type": "Credit",
                "is_credit": True,
                "category": "Booking Payment",
                "payment_method": "Booking Settlement",
                "method_key": "booking",
                "amount": booking.total_price,
                "created_at": txn_date,
            })

    # Optional: include Subscription / Commission payouts if the model exists in your project
    try:
        from operations.models import Payout  # adjust app path if applicable

        for payout in Payout.objects.filter(store=store):
            payout_amt = getattr(payout, "amount", ZERO) or ZERO
            total_debits += payout_amt
            transactions.append({
                "reference": getattr(payout, "reference", f"PAY-{payout.pk}"),
                "source_ref": "Platform",
                "description": getattr(payout, "description", "Monthly subscription / commission settlement"),
                "entry_type": "Debit",
                "is_credit": False,
                "category": "Platform Fee",
                "payment_method": "Platform Billing",
                "method_key": "platform",
                "amount": payout_amt,
                "created_at": payout.created_at,
            })
    except Exception:
        pass

    # Sort newest first
    transactions.sort(key=lambda t: t["created_at"], reverse=True)

    # Apply entry type & method filters
    if entry_filter == "credit":
        transactions = [t for t in transactions if t["is_credit"]]
    elif entry_filter == "debit":
        transactions = [t for t in transactions if not t["is_credit"]]

    if method_filter != "all":
        transactions = [t for t in transactions if t["method_key"] == method_filter]

    net_balance = total_credits - total_debits

    # CSV Export support (?export=csv)
    if request.GET.get("export") == "csv":
        currency = getattr(store, "currency", "Rs")
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        assert store is not None
        response["Content-Disposition"] = f'attachment; filename="{store.slug or "store"}-transactions.csv"'
        writer = csv.writer(response)
        writer.writerow(["Txn ID", "Source Ref", "Description", "Category", "Type", "Method", f"Amount ({currency})", "Date"])
        for txn in transactions:
            signed_amt = txn["amount"] if txn["is_credit"] else -txn["amount"]
            writer.writerow([
                txn["reference"],
                txn["source_ref"],
                txn["description"],
                txn["category"],
                txn["entry_type"],
                txn["payment_method"],
                f"{signed_amt:.2f}",
                txn["created_at"].strftime("%Y-%m-%d %H:%M"),
            ])
        return response

    context = {
        "store": store,
        "page_title": "Transactions",
        "transactions": transactions,
        "entry_filter": entry_filter,
        "method_filter": method_filter,
        "payment_methods": Order.PaymentMethod.choices,
        "stats": {
            "total_credits": total_credits,
            "total_debits": total_debits,
            "net_balance": net_balance,
            "txn_count": len(transactions),
        },
    }
    return render(request, "shopkeeper/finance/transactions.html", context)

# --- COMMUNICATION ---
@login_required
def reviews_list(request):
    """
    Store review analytics, 1-5 star breakdown, monthly rating trends,
    top/lowest-rated item breakdown, and DataTables management with vendor replies.
    """
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    rating_filter = request.GET.get("rating", "all").strip()
    reply_filter = request.GET.get("reply", "all").strip().lower()
    status_filter = request.GET.get("status", "all").strip().lower()

    all_reviews = Review.objects.filter(store=store).select_related(
        "author",
        "product",
        "service",
        "order_item__order",
        "booking__slot",
        "replied_by",
    )
    published_reviews = all_reviews.filter(status=Review.Status.PUBLISHED)

    # Core KPIs (calculated from published reviews)
    agg = published_reviews.aggregate(
        avg_rating=Avg("overall_rating"),
        total_published=Count("id"),
        r5=Count("id", filter=Q(overall_rating=5)),
        r4=Count("id", filter=Q(overall_rating=4)),
        r3=Count("id", filter=Q(overall_rating=3)),
        r2=Count("id", filter=Q(overall_rating=2)),
        r1=Count("id", filter=Q(overall_rating=1)),
        replied_count=Count("id", filter=~Q(reply_text="")),
        positive_count=Count("id", filter=Q(overall_rating__gte=4)),
        product_reviews_count=Count("id", filter=Q(order_item__isnull=False)),
        booking_reviews_count=Count("id", filter=Q(booking__isnull=False)),
    )

    total_published = agg["total_published"] or 0
    avg_rating = round(Decimal(str(agg["avg_rating"] or 0)), 2)
    replied_count = agg["replied_count"] or 0
    unreplied_count = max(total_published - replied_count, 0)
    response_rate = (
        round((replied_count / total_published) * 100, 1) if total_published else 0
    )
    positive_rate = (
        round(((agg["positive_count"] or 0) / total_published) * 100, 1)
        if total_published
        else 0
    )
    hidden_count = all_reviews.filter(status=Review.Status.HIDDEN).count()

    # 5-star to 1-star breakdown rows for progress bars + doughnut chart
    star_breakdown = []
    for star in (5, 4, 3, 2, 1):
        count = agg[f"r{star}"] or 0
        pct = round((count / total_published) * 100, 1) if total_published else 0
        star_breakdown.append({
            "star": star,
            "count": count,
            "pct": pct,
        })

    # Per-Product & Per-Service Breakdown (Top / Lowest rated offerings)
    item_breakdown = []
    product_groups = (
        published_reviews.filter(product__isnull=False)
        .values("product_id", "product__name")
        .annotate(avg=Avg("overall_rating"), count=Count("id"))
        .order_by("-count", "-avg")
    )
    for row in product_groups:
        item_breakdown.append({
            "name": row["product__name"],
            "type": "Product",
            "avg": round(Decimal(str(row["avg"])), 2),
            "count": row["count"],
        })

    service_groups = (
        published_reviews.filter(service__isnull=False)
        .values("service_id", "service__name")
        .annotate(avg=Avg("overall_rating"), count=Count("id"))
        .order_by("-count", "-avg")
    )
    for row in service_groups:
        item_breakdown.append({
            "name": row["service__name"],
            "type": "Service",
            "avg": round(Decimal(str(row["avg"])), 2),
            "count": row["count"],
        })

    item_breakdown.sort(key=lambda x: (x["count"], x["avg"]), reverse=True)

    # 6-Month Rating & Review Volume Trend (for Chart.js)
    today = timezone.localdate()
    six_months_ago = (today.replace(day=1) - timedelta(days=150)).replace(day=1)
    monthly_rows = (
        published_reviews.filter(created_at__date__gte=six_months_ago)
        .annotate(month=TruncMonth("created_at"))
        .values("month")
        .annotate(avg_rating=Avg("overall_rating"), count=Count("id"))
        .order_by("month")
    )
    monthly_map = {
        row["month"].date().replace(day=1): {
            "avg": round(float(row["avg_rating"]), 2),
            "count": row["count"],
        }
        for row in monthly_rows
        if row["month"]
    }

    month_labels = []
    month_counts = []
    month_avgs = []
    for offset in range(5, -1, -1):
        m_date = (today.replace(day=1) - timedelta(days=offset * 28)).replace(day=1)
        month_labels.append(m_date.strftime("%b %Y"))
        entry = monthly_map.get(m_date, {"avg": 0, "count": 0})
        month_counts.append(entry["count"])
        month_avgs.append(entry["avg"])

    chart_payload = {
        "star_labels": ["5 ★", "4 ★", "3 ★", "2 ★", "1 ★"],
        "star_counts": [agg["r5"] or 0, agg["r4"] or 0, agg["r3"] or 0, agg["r2"] or 0, agg["r1"] or 0],
        "month_labels": month_labels,
        "month_counts": month_counts,
        "month_avgs": month_avgs,
    }

    # Filtered queryset for DataTables
    reviews = all_reviews.order_by("-created_at")

    if rating_filter in ("1", "2", "3", "4", "5"):
        reviews = reviews.filter(overall_rating=int(rating_filter))

    if reply_filter == "unreplied":
        reviews = reviews.filter(reply_text="")
    elif reply_filter == "replied":
        reviews = reviews.exclude(reply_text="")

    if status_filter == "published":
        reviews = reviews.filter(status=Review.Status.PUBLISHED)
    elif status_filter == "hidden":
        reviews = reviews.filter(status=Review.Status.HIDDEN)

    context = {
        "store": store,
        "page_title": "Reviews & Ratings",
        "reviews": reviews[:500],
        "rating_filter": rating_filter,
        "reply_filter": reply_filter,
        "status_filter": status_filter,
        "star_breakdown": star_breakdown,
        "item_breakdown": item_breakdown[:8],
        "chart_payload_json": json.dumps(chart_payload),
        "stats": {
            "avg_rating": avg_rating,
            "total_published": total_published,
            "replied_count": replied_count,
            "unreplied_count": unreplied_count,
            "response_rate": response_rate,
            "positive_rate": positive_rate,
            "hidden_count": hidden_count,
            "product_reviews_count": agg["product_reviews_count"] or 0,
            "booking_reviews_count": agg["booking_reviews_count"] or 0,
        },
    }
    return render(request, "shopkeeper/communication/reviews.html", context)


@login_required
@require_POST
def review_reply(request, pk):
    """Adds, updates, or removes a vendor reply using Review.add_reply / remove_reply."""
    store, redirect_response = _get_vendor_store(request)
    if redirect_response:
        return redirect_response

    review = get_object_or_404(Review, store=store, pk=pk)
    action = request.POST.get("action", "save").strip()

    try:
        if action == "remove":
            review.remove_reply()
            messages.info(request, "Your reply was removed.")
        else:
            reply_text = request.POST.get("reply_text", "").strip()
            review.add_reply(text=reply_text, by=request.user)
            messages.success(request, "Reply posted to review.")
    except ValidationError as exc:
        messages.error(request, exc.message)

    return redirect("shopkeeper:reviews")

@login_required
def seller_submit_complaint(request):
    store = _get_seller_store(request)

    # Optional pre-fill from dashboard action links (e.g., ?review=12 or ?order=88)
    initial = {}
    if request.GET.get("review", "").isdigit():
        initial["review"] = int(request.GET["review"])
        initial["category"] = Complaint.Category.REVIEW_ABUSE
    elif request.GET.get("order", "").isdigit():
        initial["order"] = int(request.GET["order"])
        initial["category"] = Complaint.Category.ORDER_ISSUE
    elif request.GET.get("booking", "").isdigit():
        initial["booking"] = int(request.GET["booking"])
        initial["category"] = Complaint.Category.BOOKING_ISSUE

    if request.method == "POST":
        form = SellerComplaintForm(
            request.POST, request.FILES, store=store, user=request.user
        )
        if form.is_valid():
            complaint = form.save()

            level = (
                AdminNotification.Level.DANGER
                if complaint.priority == Complaint.Priority.URGENT
                else AdminNotification.Level.WARNING
            )
            AdminNotification.objects.create(
                category=AdminNotification.Category.COMPLAINT,
                level=level,
                title=f"[Vendor: {store.name}] {complaint.reference} — {complaint.subject[:80]}", # type: ignore
                message=(
                    f"Store '{store.name}' submitted a {complaint.get_category_display()} " # type: ignore
                    f"ticket (Priority: {complaint.get_priority_display()})."
                ),
                action_url=f"/admin/operations/complaint/{complaint.pk}/change/",
            )

            messages.success(
                request,
                f"Support ticket {complaint.reference} has been logged. Our operations team will review it shortly.",
            )
            return redirect(reverse("shopkeeper:support"))
    else:
        form = SellerComplaintForm(initial=initial, store=store, user=request.user)

    tickets = (
        Complaint.objects.filter(
            Q(store=store) | Q(reporter=request.user)
        )
        .select_related("order", "booking", "review")
        .order_by("-created_at")
    )

    status_counts = tickets.aggregate(
        open=Count("id", filter=Q(status=Complaint.Status.OPEN)),
        in_progress=Count("id", filter=Q(status=Complaint.Status.IN_PROGRESS)),
        resolved=Count("id", filter=Q(status=Complaint.Status.RESOLVED)),
        dismissed=Count("id", filter=Q(status=Complaint.Status.DISMISSED)),
    )

    return render(
        request,
        "shopkeeper/communication/support.html",
        {
            "page_title": "Log a Complaint / Support Ticket",
            "store": store,
            "form": form,
            "tickets": tickets,
            "status_counts": status_counts,
        },
    )