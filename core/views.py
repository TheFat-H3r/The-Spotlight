from datetime import timedelta
from itertools import chain
from operator import attrgetter

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import F, Q, CharField, Value
from django.forms import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views import View
from core.forms import ComplaintForm, ContactForm
from marketing.models import AdPlacement, Advertisement, Announcement
from operations.models import AdminNotification, Complaint
from stores.models import BusinessType, Category, Product, Review, Service, Store
from transactions.models import Booking, Order, OrderItem

base_live = Advertisement.objects.live() # type: ignore

def get_active_flash_sales(limit: int | None = None):
    now = timezone.now()

    active_flash_filter = (
        Q(is_available=True)
        & Q(is_flash_sale=True)
        & (Q(flash_sale_end__isnull=True) | Q(flash_sale_end__gt=now))
    )

    products = (
        Product.objects.filter(active_flash_filter)
        .select_related("store", "category")
        .annotate(listing_kind=Value("product", output_field=CharField()))
        .order_by("-created_at")
    )

    services = (
        Service.objects.filter(active_flash_filter)
        .select_related("store", "category")
        .annotate(listing_kind=Value("service", output_field=CharField()))
        .order_by("-created_at")
    )

    combined = sorted(
        chain(products, services),
        key=attrgetter("created_at"),
        reverse=True,
    )

    end_dates = [
        item.flash_sale_end
        for item in combined
        if item.flash_sale_end is not None
    ]
    flash_sale_end = min(end_dates) if end_dates else None

    if limit is not None:
        combined = combined[:limit]

    return combined, flash_sale_end

def get_active_one_time_deals(limit=4):
    now = timezone.now()
    active_filter = Q(is_available=True, is_one_time_deal=True) & (
        Q(one_time_deal_end__isnull=True) | Q(one_time_deal_end__gt=now)
    )

    product_deals = list(
        Product.objects.filter(active_filter)
        .select_related("store", "store__business_type", "category")
        .order_by("-created_at")[:limit]
    )
    service_deals = list(
        Service.objects.filter(active_filter)
        .select_related("store", "store__business_type", "category")
        .order_by("-created_at")[:limit]
    )

    # Combine both lists, sort newest first, and slice to limit
    combined = sorted(
        product_deals + service_deals,
        key=lambda obj: obj.created_at,
        reverse=True,
    )
    return combined[:limit]

# --- Main & Static Pages ---
def home(request):
    
    products = (
        Product.objects.filter(is_available=True)
        #.filter(is_flash_sale=False, is_one_time_deal=False)
        .select_related("store", "store__business_type", "category")
        .order_by("-is_featured", "-created_at")[:8]
    )
    services = (
        Service.objects.filter(is_available=True)
        .filter(is_flash_sale=False, is_one_time_deal=False)
        .select_related("store", "store__business_type", "category")
        .order_by("-is_featured", "-created_at")[:8]
    )
    
    announcements = Announcement.objects.filter(is_active=True).order_by("-created_at")[:4]
    one_time_deals = get_active_one_time_deals(limit=4)
    featured_reviews = (
        Review.objects.filter(status="published")
        .select_related("author", "store")
        .order_by("-overall_rating", "-created_at")[:6]
    )
    
    categories = Category.objects.all()
    flash_sales, flash_sale_end = get_active_flash_sales(limit=4)
    best_sellers = (
        Store.objects.filter(status="active", is_featured=True)
        .select_related("business_type")
        .order_by("-rating_average", "name")[:6]
    )

    slider_ads = (
        Advertisement.objects.live() # type: ignore
            .order_by('-created_at')
    )

    special_1_ads = (
        AdPlacement.objects.select_related('advertisement', 'advertisement__store')
            .filter(
                zone=AdPlacement.Zone.SPECIAL_1,
                is_active=True,
                advertisement__in=Advertisement.objects.live(),  # type: ignore
            )
            .order_by('-priority', '-advertisement__created_at')[:2]
    )

    special_2_ads = (
        AdPlacement.objects.select_related('advertisement', 'advertisement__store')
            .filter(
                zone=AdPlacement.Zone.SPECIAL_2,
                is_active=True,
                advertisement__in=Advertisement.objects.live(),  # type: ignore
            )
            .order_by('-priority', '-advertisement__created_at')[:2]
    )

    context = {
        "slider_ads": slider_ads,
        "featured_products": Product.objects.filter(is_available=True, is_featured=True),
        "all_products": products,
        "one_time_deals": one_time_deals,
        "all_services": services,
        "featured_services": Service.objects.filter(is_available=True, is_featured=True)[:4],
        "special_1_ads": special_1_ads,
        "special_2_ads": special_2_ads,
        "announcements": announcements,
        "featured_reviews": featured_reviews,
        "categories": categories,
        "flash_sales": flash_sales,
        "flash_sale_end": flash_sale_end,
        "best_sellers": best_sellers,
    }
    return render(request, "core/home.html", context)

def about(request):
    return render(request, 'core/about.html')

class ContactView(View):
    template_name = "core/contact.html"

    def _get_initial(self, request):
        if request.user.is_authenticated:
            return {
                "name": request.user.get_full_name() or request.user.email,
                "email": request.user.email,
            }
        return {}

    def get(self, request):
        form = ContactForm(initial=self._get_initial(request))
        return render(request, self.template_name, {"form": form})

    def post(self, request):
        form = ContactForm(request.POST)
        if form.is_valid():
            name = form.cleaned_data["name"].strip()
            email = form.cleaned_data["email"].strip()
            subject = form.cleaned_data["subject"].strip()
            body = form.cleaned_data["message"].strip()

            account_tag = (
                f"Authenticated User (ID: {request.user.pk})"
                if request.user.is_authenticated
                else "Guest Visitor"
            )

            AdminNotification.objects.create(
                recipient=None,  # Shared operations-wide alert visible to all staff
                category=AdminNotification.Category.SYSTEM,
                level=AdminNotification.Level.INFO,
                title=f"Contact Inquiry: {subject}"[:160],
                message=(
                    f"From: {name} <{email}>\n"
                    f"Source: {account_tag}\n"
                    f"Subject: {subject}\n\n"
                    f"{body}"
                ),
                action_url=f"mailto:{email}?subject=Re: {subject}"[:255],
            )

            # Reset form after successful submission
            fresh_form = ContactForm(initial=self._get_initial(request))
            return render(
                request,
                self.template_name,
                {
                    "form": fresh_form,
                    "submitted_success": True,
                    "sender_email": email,
                },
            )

        return render(request, self.template_name, {"form": form})

def submit_complaint(request):
    # Optional pre-fill from query params (e.g., "Report Order" or "Report Store" button)
    initial = {}
    linked_context = {}

    store_id = request.GET.get("store")
    order_id = request.GET.get("order")
    booking_id = request.GET.get("booking")
    review_id = request.GET.get("review")

    if store_id and store_id.isdigit():
        store = Store.objects.filter(pk=store_id).first()
        if store:
            initial["store"] = store
            linked_context["store"] = store

    if order_id and order_id.isdigit() and request.user.is_authenticated:
        order = Order.objects.filter(pk=order_id, user=request.user).first()
        if order:
            initial["order"] = order
            initial["category"] = Complaint.Category.ORDER_ISSUE
            linked_context["order"] = order

    if booking_id and booking_id.isdigit() and request.user.is_authenticated:
        booking = Booking.objects.filter(pk=booking_id, user=request.user).first()
        if booking:
            initial["booking"] = booking
            initial["category"] = Complaint.Category.BOOKING_ISSUE
            linked_context["booking"] = booking

    if review_id and review_id.isdigit():
        review = Review.objects.filter(pk=review_id).first()
        if review:
            initial["review"] = review
            initial["category"] = Complaint.Category.REVIEW_ABUSE
            linked_context["review"] = review

    if request.method == "POST":
        form = ComplaintForm(request.POST, request.FILES, user=request.user)
        if form.is_valid():
            complaint = form.save()

            # Trigger operations-wide AdminNotification
            level = (
                AdminNotification.Level.DANGER
                if complaint.priority == Complaint.Priority.URGENT
                else AdminNotification.Level.WARNING
            )
            reporter_label = (
                request.user.get_full_name() or request.user.email
                if request.user.is_authenticated
                else "Guest User"
            )
            AdminNotification.objects.create(
                category=AdminNotification.Category.COMPLAINT,
                level=level,
                title=f"New Complaint {complaint.reference}: {complaint.subject[:100]}",
                message=f"Submitted by {reporter_label} ({complaint.get_category_display()}).",
                action_url=f"/admin/operations/complaint/{complaint.pk}/change/",
            )

            # Store reference in session to show confirmation banner on redirect
            request.session["last_complaint_ref"] = complaint.reference
            messages.success(
                request,
                f"Your complaint has been logged under reference {complaint.reference}.",
            )
            return redirect(reverse("core:home"))
    else:
        form = ComplaintForm(initial=initial, user=request.user)

    submitted_ref = request.session.pop("last_complaint_ref", None)

    return render(
        request,
        "core/support.html",
        {
            "form": form,
            "linked_context": linked_context,
            "submitted_ref": submitted_ref,
        },
    )

def faq(request):
    return render(request, 'core/faq.html')

def report(request, slug, store):
    return render(request, 'core/report.html')


def privacy(request):
    return render(request, 'core/privacy.html')

def terms(request):
    return render(request, 'core/terms.html')


# --- Catalog: Products, Services & Stores ---
def global_search(request):
    query = request.GET.get('q', '').strip()
    search_type = request.GET.get('type', 'all')

    stores = Store.objects.none()
    products = Product.objects.none()
    services = Service.objects.none()

    if query:
        if search_type in ('all', 'store'):
            stores = Store.objects.filter(
                Q(name__icontains=query) | Q(description__icontains=query)
            )

        if search_type in ('all', 'product'):
            products = Product.objects.filter(
                Q(name__icontains=query) | Q(description__icontains=query)
            )

        if search_type in ('all', 'service'):
            services = Service.objects.filter(
                Q(name__icontains=query) | Q(description__icontains=query)
            )

    total_results = stores.count() + products.count() + services.count()

    context = {
        'query': query,
        'search_type': search_type,
        'stores': stores,
        'products': products,
        'services': services,
        'total_results': total_results,
    }
    return render(request, 'core/search_results.html', context)


def product_list(request):
    products = (
        Product.objects
        .filter(is_available=True)
        .select_related("category", "store")
        .order_by("-is_featured", "-created_at")
    )

    categories = (
        Product.objects
        .filter(is_available=True, category__isnull=False)
        .values("category_id", "category__name")
        .order_by("category__name")
        .distinct()
    )
    
    random_products_ads = (
        AdPlacement.objects.select_related('advertisement', 'advertisement__store')
            .filter(
                zone=AdPlacement.Zone.RANDOM_POOL,
                is_active=True,
                advertisement__ad_type=Advertisement.AdType.PRODUCT,
                advertisement__in=Advertisement.objects.live(), # type: ignore
            )
            .order_by('?')[:2]
        )
    
    category_id = request.GET.get("category")

    if category_id:
        products = products.filter(category_id=category_id)

    # Pagination: 12 products per page
    paginator = Paginator(products, 12)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    context = {
        "products": page_obj,
        "page_obj": page_obj,
        "categories": categories,
        "total_products": paginator.count,
        "selected_category": category_id,
        "random_products_ads": random_products_ads,
    }

    return render(request, "core/product_list.html", context)

def product_detail(request, slug):
    product = get_object_or_404(
        Product.objects.select_related("category", "store"),
        slug=slug,
        is_available=True,
    )

    related_products = Product.objects.none()

    if product.category_id:
        related_products = (
            Product.objects
            .filter(
                category_id=product.category_id,
                is_available=True,
            )
            .exclude(pk=None)
            .select_related("store", "category")
            .order_by("-is_featured", "-created_at")[:4]
        )

    context = {
        "product": product,
        "related_products": related_products,
    }
    return render(request, "core/product_detail.html", context)

def service_list(request):
    services = (
        Service.objects
        .filter(is_available=True)
        .select_related("category", "store")
        .order_by("-is_featured", "-created_at")
    )

    categories = (
        Service.objects
        .filter(is_available=True, category__isnull=False)
        .values("category_id", "category__name")
        .order_by("category__name")
        .distinct()
    )
    
    random_services_ads = (
        AdPlacement.objects.select_related('advertisement', 'advertisement__store')
            .filter(
                zone=AdPlacement.Zone.RANDOM_POOL,
                is_active=True,
                advertisement__ad_type=Advertisement.AdType.SERVICE,
                advertisement__in=Advertisement.objects.live(), # type: ignore
            )
            .order_by('?')[:2]
        )

    # Category filtering
    category_id = request.GET.get("category")

    if category_id:
        services = services.filter(category_id=category_id)

    # Pagination
    paginator = Paginator(services, 12)
    page_obj = paginator.get_page(request.GET.get("page"))

    context = {
        "services": page_obj,
        "page_obj": page_obj,
        "categories": categories,
        "total_services": paginator.count,
        "selected_category": category_id,
        "random_services_ads": random_services_ads,
    }

    return render(request, "core/service_list.html", context)

def service_detail(request, store_slug, service_slug):
    service = get_object_or_404(
            Service.objects.select_related("category", "store"),
            slug=service_slug,
            store__slug=store_slug,
            is_available=True,
        )
    
    related_services = Service.objects.none()
    
    if service.category_id:
        related_services = (
                Service.objects
                .filter(
                    category_id=service.category_id,
                    is_available=True,
                )
                .exclude(pk=None)
                .select_related("store", "category")
                .order_by("-is_featured", "-created_at")[:4]
            )
    
    context = {
            "service": service,
            "related_services": related_services,
        }
    
    return render(request, 'core/service_detail.html', context)

def category_items_view(request, category_slug=None):
    categories = BusinessType.objects.all().order_by("name")
    business_type = None

    if category_slug:
        business_type = get_object_or_404(BusinessType, slug=category_slug)

    # Optional ?type=products or ?type=services filter
    requested_type = request.GET.get("type")
    if requested_type not in (BusinessType.StoreType.PRODUCTS, BusinessType.StoreType.SERVICES):
        requested_type = None

    # Determine which catalogs to fetch based on BusinessType.store_type
    if business_type:
        allowed_store_type = business_type.store_type
        if allowed_store_type == BusinessType.StoreType.PRODUCTS:
            fetch_products, fetch_services = True, False
        elif allowed_store_type == BusinessType.StoreType.SERVICES:
            fetch_products, fetch_services = False, True
        else:  # BusinessType.StoreType.BOTH
            fetch_products = requested_type in (None, BusinessType.StoreType.PRODUCTS)
            fetch_services = requested_type in (None, BusinessType.StoreType.SERVICES)
    else:
        fetch_products = requested_type in (None, BusinessType.StoreType.PRODUCTS)
        fetch_services = requested_type in (None, BusinessType.StoreType.SERVICES)

    products_list = []
    services_list = []

    if fetch_products:
        products_qs = Product.objects.select_related("store", "store__business_type").filter(
            is_available=True
        )
        if business_type:
            # Adjust to .filter(business_type=business_type) if Product has a direct FK to BusinessType
            products_qs = products_qs.filter(store__business_type=business_type)

        for product in products_qs:
            product.listing_kind = "product" # type: ignore
            products_list.append(product)

    if fetch_services:
        services_qs = Service.objects.select_related("store", "store__business_type").filter(
            is_available=True
        )
        if business_type:
            # Adjust to .filter(business_type=business_type) if Service has a direct FK to BusinessType
            services_qs = services_qs.filter(store__business_type=business_type)

        for service in services_qs:
            service.listing_kind = "service" # type: ignore
            services_list.append(service)

    # Merge and sort newest first by created_at
    combined_items = sorted(
        chain(products_list, services_list),
        key=attrgetter("created_at"),
        reverse=True,
    )

    paginator = Paginator(combined_items, 12)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    context = {
        "business_type": business_type,
        "categories": categories,
        "item_type": requested_type,
        "items": page_obj,
        "page_obj": page_obj,
        "total_items": paginator.count,
    }
    return render(request, "core/category_detail.html", context)

def store_list(request):
    stores = Store.objects.filter(status="active").select_related("business_type")
    
    random_offers_ads = (
        AdPlacement.objects.select_related('advertisement', 'advertisement__store')
            .filter(
                zone=AdPlacement.Zone.RANDOM_POOL,
                is_active=True,
                advertisement__in=Advertisement.objects.live(), # type: ignore
            )
            .order_by('-priority', '-id')[:2]
        )

    # 1. Search Query
    search_query = request.GET.get("q", "").strip()
    if search_query:
        stores = stores.filter(
            Q(name__icontains=search_query)
            | Q(description__icontains=search_query)
        )

    # 2. Category (business_type) Filter
    selected_category = request.GET.get("category", "").strip()
    if selected_category:
        stores = stores.filter(business_type_id=selected_category)

    # 3. Sort Options
    sort_by = request.GET.get("sort", "newest").strip()
    if sort_by == "name_asc":
        stores = stores.order_by("name")
    elif sort_by == "name_desc":
        stores = stores.order_by("-name")
    elif sort_by == "rating":
        stores = stores.order_by("-rating_average", "-created_at")
    else:  # default: newest
        sort_by = "newest"
        stores = stores.order_by("-created_at")

    # 4. Categories (business_types) for Sidebar
    categories = (
        Store.objects.filter(status="active", business_type__isnull=False)
        .values("business_type_id", "business_type__name")
        .distinct()
        .order_by("business_type__name")
    )

    total_stores = stores.count()

    # 5. Pagination (9 stores per page fits a 3-column grid evenly)
    paginator = Paginator(stores, 9)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)

    context = {
        "stores": page_obj,
        "page_obj": page_obj,
        "categories": categories,
        "total_stores": total_stores,
        "selected_category": selected_category,
        "search_query": search_query,
        "sort_by": sort_by,
        "random_offers_ads": random_offers_ads,
    }
    return render(request, "core/store_list.html", context)

def store_detail(request, slug):
    store = get_object_or_404(
        Store.objects.select_related("business_type"),
        slug=slug
    )

    store_type = store.business_type.store_type

    products = Product.objects.none()
    services = Service.objects.none()

    if store_type in ["products", "both"]:
        products = Product.objects.filter(
            store=store,
            is_available=True
        ).select_related("category").order_by(
            "-is_featured", "-created_at"
        )

    if store_type in ["services", "both"]:
        services = Service.objects.filter(
            store=store,
            is_available=True
        ).select_related("category").order_by(
            "-is_featured", "-created_at"
        )

    # Collect unique categories from this store's products and services.
    categories = {}

    for category in products.values(
        "category_id", "category__name"
    ).distinct():
        if category["category_id"]:
            categories[category["category_id"]] = {
                "id": category["category_id"],
                "name": category["category__name"],
            }

    for category in services.values(
        "category_id", "category__name"
    ).distinct():
        if category["category_id"]:
            categories[category["category_id"]] = {
                "id": category["category_id"],
                "name": category["category__name"],
            }

    context = {
        "store": store,
        "products": products,
        "services": services,
        "categories": list(categories.values()),
        "total_items": products.count() + services.count(),
    }

    return render(request, "core/store_detail.html", context)

def flash_sale(request):
    now = timezone.now()

    active_flash_filter = (
        Q(is_available=True)
        & Q(is_flash_sale=True)
        & Q(is_one_time_deal=False)
        & (Q(flash_sale_end__isnull=True) | Q(flash_sale_end__gt=now))
    )

    products = (
        Product.objects.filter(active_flash_filter)
        .select_related("store", "category")
        .annotate(listing_kind=Value("product", output_field=CharField()))
        .order_by("-created_at")
    )

    services = (
        Service.objects.filter(active_flash_filter)
        .select_related("store", "category")
        .annotate(listing_kind=Value("service", output_field=CharField()))
        .order_by("-created_at")
    )

    combined_items = sorted(
        chain(products, services),
        key=attrgetter("created_at"),
        reverse=True,
    )

    # Use the nearest active flash_sale_end from the items for the countdown banner
    end_dates = [
        item.flash_sale_end
        for item in combined_items
        if item.flash_sale_end
    ]
    flash_sale_end = min(end_dates) if end_dates else None

    paginator = Paginator(combined_items, 12)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)
    
    random_offers_ads = (
            AdPlacement.objects.select_related('advertisement', 'advertisement__store')
                .filter(
                    zone=AdPlacement.Zone.RANDOM_POOL,
                    is_active=True,
                    advertisement__in=Advertisement.objects.live(), # type: ignore
                )
                .order_by('-priority', '-id')
            )

    context = {
        "flash_items": page_obj,
        "page_obj": page_obj,
        "total_flash_items": paginator.count,
        "flash_sale_end": flash_sale_end,
        "random_offers_ads": random_offers_ads,
    }
    return render(request, "core/flash-sale.html", context)

def one_time_deals(request):
    now = timezone.now()

    active_one_time_filter = (
        Q(is_available=True)
        & Q(is_one_time_deal=True)
        & Q(is_flash_sale=False)
        & (Q(one_time_deal_end__isnull=True) | Q(one_time_deal_end__gt=now))
    )

    products = (
        Product.objects.filter(active_one_time_filter)
        .select_related("store", "category")
        .annotate(listing_kind=Value("product", output_field=CharField()))
        .order_by("-created_at")
    )

    services = (
        Service.objects.filter(active_one_time_filter)
        .select_related("store", "category")
        .annotate(listing_kind=Value("service", output_field=CharField()))
        .order_by("-created_at")
    )

    combined_items = sorted(
        chain(products, services),
        key=attrgetter("created_at"),
        reverse=True,
    )

    paginator = Paginator(combined_items, 12)
    page_number = request.GET.get("page")
    page_obj = paginator.get_page(page_number)
    
    random_offers_ads = (
            AdPlacement.objects.select_related('advertisement', 'advertisement__store')
                .filter(
                    zone=AdPlacement.Zone.RANDOM_POOL,
                    is_active=True,
                    advertisement__in=Advertisement.objects.live(), # type: ignore
                )
                .order_by('-priority', '-id')
            )

    context = {
        "deal_items": page_obj,
        "page_obj": page_obj,
        "total_deal_items": paginator.count,
        "random_offers_ads": random_offers_ads,
    }
    return render(request, "core/one-time-deals.html", context)

@login_required
def submit_store_review(request, slug):
    store = get_object_or_404(Store.objects.select_related("business_type"), slug=slug)

    # Prevent store owners from reviewing their own store
    if getattr(store, "owner_id", None) == request.user.id:
        messages.warning(request, "You cannot submit a review for your own store.")
        return redirect("core:store_detail", slug=store.slug)

    store_type = getattr(getattr(store, "business_type", None), "store_type", "products")
    is_service = store_type == "services"
    

    orders = Order.objects.none()
    bookings = Booking.objects.none()

    if is_service:
        bookings = (
            Booking.objects.filter(
                customer=request.user,
                service__store=store,
                status="completed",
            )
            .select_related("service")
            .order_by("-created_at")
        )
        if not bookings.exists():
            messages.warning(
                request,
                "You can only review a service provider after completing a booking.",
            )
            return redirect("core:store_detail", slug=store.slug)
    else:
        orders = (
            Order.objects.filter(
                customer=request.user,
                store=store,
                status="completed",
            )
            .prefetch_related("items")
            .order_by("-created_at")
        )
        if not orders.exists():
            messages.warning(
                request,
                "You can only review a store after completing an order from it.",
            )
            return redirect("core:store_detail", slug=store.slug)

    existing_review = Review.objects.filter(store=store, author=request.user).first()

    if request.method == "POST":
        try:
            rating = int(request.POST.get("rating", 0))
        except (ValueError, TypeError):
            rating = 0

        title = request.POST.get("title", "").strip()
        comment = request.POST.get("comment", "").strip()

        def render_form(error_msg):
            messages.error(request, error_msg)
            return render(
                request,
                "core/review_form.html",
                {
                    "store": store,
                    "is_service": is_service,
                    "orders": orders,
                    "bookings": bookings,
                    "existing_review": existing_review,
                    "submitted_rating": rating,
                    "submitted_title": title,
                    "submitted_comment": comment,
                },
            )

        if rating < 1 or rating > 5:
            return render_form("Please select a star rating between 1 and 5.")

        review_defaults = {
            "overall_rating": rating,
            "body": comment,
            "title": title,
        }

        if is_service:
            selected_booking_id = request.POST.get("booking_id")
            if selected_booking_id:
                booking = bookings.filter(pk=selected_booking_id).first()
            elif existing_review and existing_review.booking:
                booking = existing_review.booking
            else:
                booking = bookings.first()

            if not booking:
                return render_form("A valid completed booking is required to submit a review.")

            review_defaults["booking"] = booking
            review_defaults["order_item"] = None
        else:
            selected_item_id = request.POST.get("order_item_id")
            if selected_item_id:
                order_item = OrderItem.objects.filter(
                    pk=selected_item_id,
                    order__in=orders,
                ).first()
            elif existing_review and existing_review.order_item:
                order_item = existing_review.order_item
            else:
                order = orders.first()
                order_item = OrderItem.objects.filter(order=order).first()

            if not order_item:
                return render_form("A valid completed order item is required to submit a review.")

            review_defaults["order_item"] = order_item
            review_defaults["booking"] = None

        try:
            _, created = Review.objects.update_or_create(
                store=store,
                author=request.user,
                defaults=review_defaults,
            )
        except ValidationError as exc:
            return render_form(exc.messages[0] if exc.messages else "Could not submit review.")

        if created:
            messages.success(request, f"Thank you! Your review for {store.name} has been posted.")
        else:
            messages.success(request, f"Your review for {store.name} has been updated.")

        return redirect("core:store_detail", slug=store.slug)

    context = {
        "store": store,
        "is_service": is_service,
        "orders": orders,
        "bookings": bookings,
        "existing_review": existing_review,
        "submitted_rating": existing_review.overall_rating if existing_review else 5,
        "submitted_title": getattr(existing_review, "title", "") if existing_review else "",
        "submitted_comment": existing_review.body if existing_review else "",
    }
    return render(request, "core/review_form.html", context)

#Status pages 

def custom_401(request): return render(request, 'errors/401.html', status=401)

def custom_408(request): return render(request, 'errors/408.html', status=408)

def custom_429(request): return render(request, 'errors/429.html', status=429)

def custom_503(request): return render(request, 'errors/503.html', status=503)