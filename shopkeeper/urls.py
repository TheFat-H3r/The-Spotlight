from django.urls import path
from . import views

app_name = "shopkeeper"

urlpatterns = [
    # Overview & Notifications
    path("", views.home, name="home"),
    path("analytics/", views.analytics_reports, name="analytics"),

    # Notifications
    path("notifications/", views.notifications_list, name="notifications"),
    path("notifications/mark-all-read/", views.notification_mark_all_read, name="notification_mark_all_read"),
    path("notifications/<int:pk>/read/", views.notification_mark_read, name="notification_mark_read"),
    path("notifications/<int:pk>/delete/", views.notification_delete, name="notification_delete"),

    # My Store
    path("store/profile/", views.store_profile, name="store_profile"),
    path("store/settings/", views.store_settings, name="store_settings"),
    path("store/verification/", views.business_verification, name="store_verification"),

    # Products
    # Products (Product-based stores only)
    path("products/", views.products_list, name="product_list"),
    path("products/new/", views.product_create, name="product_create"),
    path("products/approvals/", views.product_approvals, name="product_approvals"),
    path("products/<int:product_id>/edit/", views.product_edit, name="product_edit"),
    path("products/<int:product_id>/toggle/", views.product_toggle_availability, name="product_toggle_availability"),
    path("products/<int:product_id>/delete/", views.product_delete, name="product_delete"),


    # Orders
    path("orders/", views.order_list, {"status": "all"}, name="order_list"),
    path("orders/pending/", views.order_list, {"status": "pending"}, name="order_pending"),
    path("orders/completed/", views.order_list, {"status": "completed"}, name="order_completed"),
    path("orders/cancelled/", views.order_list, {"status": "cancelled"}, name="order_cancelled"),
    path("orders/<str:order_number>/status/", views.order_update_status, name="order_update_status"),
    path("inventory/", views.inventory_management, name="inventory"),

    # Services (Service-based stores only)
    path("services/", views.service_list, name="service_list"),
    path("services/new/", views.service_create, name="service_create"),
    path("services/categories/", views.service_categories, name="service_categories"),
    path("services/approvals/", views.service_approvals, name="service_approvals"),
    path("services/<int:service_id>/edit/", views.service_edit, name="service_edit"),
    path("services/<int:service_id>/toggle/", views.service_toggle_availability, name="service_toggle_availability"),
    path("services/<int:service_id>/delete/", views.service_delete, name="service_delete"),

    # Slots & Schedule (Service-based stores only)
    path("slots/", views.manage_slots, name="manage_slots"),
    path("slots/create/", views.create_slots, name="create_slots"),
    path("slots/working-hours/", views.working_hours, name="working_hours"),
    path("slots/<int:slot_id>/toggle/", views.service_slot_toggle, name="service_slot_toggle"),
    path("slots/<int:slot_id>/delete/", views.service_slot_delete, name="service_slot_delete"),
    # Bookings
    path("bookings/", views.booking_list, {"status": "all"}, name="booking_list"),
    path("bookings/pending/", views.booking_list, {"status": "pending"}, name="booking_pending"),
    path("bookings/confirmed/", views.booking_list, {"status": "confirmed"}, name="booking_confirmed"),
    path("bookings/completed/", views.booking_list, {"status": "completed"}, name="booking_completed"),
    path("bookings/cancelled/", views.booking_list, {"status": "cancelled"}, name="booking_cancelled"),
    path("bookings/<str:reference>/status/", views.booking_update_status, name="booking_update_status"),

    # Sales & CRM
    path("sales/", views.sales_list, name="sales"),
    path("sales/receipt/<str:sale_type>/<int:pk>/", views.sale_receipt, name="sale_receipt"),
    path("customers/", views.customers_list, name="customers"),

    # Marketing: Advertisements
    path("marketing/ads/", views.ad_campaigns, name="ad_campaigns"),
    path("marketing/ads/new/", views.ad_create, name="ad_create"),
    path("marketing/ads/<int:ad_id>/edit/", views.ad_edit, name="ad_edit"),
    path("marketing/ads/<int:ad_id>/toggle/", views.ad_toggle_active, name="ad_toggle_active"),
    path("marketing/ads/<int:ad_id>/delete/", views.ad_delete, name="ad_delete"),
    path("marketing/ads/performance/", views.ad_performance, name="ad_performance"),
    path("marketing/ads/approvals/", views.ad_approvals, name="ad_approvals"),

    # Marketing: Announcements
    path("marketing/announcements/", views.announcements, name="announcements"),
    path("marketing/announcements/new/", views.announcement_create, name="announcement_create"),
    path("marketing/announcements/<int:announcement_id>/edit/", views.announcement_edit, name="announcement_edit"),
    path("marketing/announcements/<int:announcement_id>/toggle/", views.announcement_toggle, name="announcement_toggle"),
    path("marketing/announcements/<int:announcement_id>/delete/", views.announcement_delete, name="announcement_delete"),

    # Financial Management
    path("finance/earnings/", views.earnings_overview, name="earnings_overview"),
    path("finance/earnings/download/", views.download_earnings_report, name="download_earnings_report"),
    path("finance/payouts/", views.payout_history, name="payout_history"),
    path("finance/payouts/<int:payout_id>/statement/", views.download_payout_statement, name="download_payout_statement"),

    path("subscriptions/my-plan/", views.my_subscription, name="my_subscription"),
    path("subscriptions/plans/", views.available_plans, name="available_plans"),
    path("subscriptions/billing/", views.billing_history, name="billing_history"),
    path("subscriptions/invoices/", views.invoices_list, name="invoices"),
    path("finance/transactions/", views.transactions_list, name="transactions"),

    # Reviews
    path("reviews/", views.reviews_list, name="reviews"),
    path("reviews/<int:pk>/reply/", views.review_reply, name="review_reply"),
    path("support/", views.seller_submit_complaint, name="support"),
]