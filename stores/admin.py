from typing import Any
from django.contrib import admin
from .models import Store, Product, Service, Category, BusinessType, Review

admin.site.register(Category)
admin.site.register(BusinessType)
admin.site.register(Store)
admin.site.register(Review)


class PromotionAdminMixin:
    """Shared admin configuration for models inheriting from PromotionMixin."""

    promotion_fieldset: tuple[str, dict[str, Any]] = (
        "Promotion / Deal Settings",
        {
            "description": (
                "Choose either Flash Sale OR One-Time Deal (not both). "
                "Leave both unchecked for a normal listing."
            ),
            "fields": (
                ("is_flash_sale", "flash_sale_end"),
                ("is_one_time_deal", "one_time_deal_end", "one_time_deal_label"),
            ),
        },
    )

    promotion_list_filter: tuple[str, ...] = (
        "is_flash_sale",
        "is_one_time_deal",
    )

    @admin.display(description="Deal Type")
    def deal_status(self, obj):
        if obj.is_flash_sale_active:
            return "Flash Sale (Active)"
        if obj.is_one_time_deal_active:
            return "One-Time Deal (Active)"
        if obj.is_flash_sale:
            return "Flash Sale (Inactive/Expired)"
        if obj.is_one_time_deal:
            return "One-Time Deal (Inactive/Expired)"
        return "Normal"


@admin.register(Product)
class ProductAdmin(PromotionAdminMixin, admin.ModelAdmin):
    list_display = (
        "name",
        "store",
        "category",
        "price",
        "price_cut",
        "stock",
        "is_available",
        "is_featured",
        "deal_status",
        "created_at",
    )
    list_filter = (
        "is_available",
        "is_featured",
        *PromotionAdminMixin.promotion_list_filter,
        "category",
        "store",
    )
    search_fields = ("name", "description", "store__name")
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ("rating_average", "rating_count", "created_at", "updated_at")
    list_editable = ("is_available", "is_featured")
    date_hierarchy = "created_at"

    fieldsets: Any = (
        (
            None,
            {
                "fields": ("store", "name", "slug", "category", "description", "image"),
            },
        ),
        (
            "Pricing & Inventory",
            {
                "fields": ("price", "price_cut", "stock", "is_available", "is_featured"),
            },
        ),
        PromotionAdminMixin.promotion_fieldset,
        (
            "Reputation & Timestamps",
            {
                "classes": ("collapse",),
                "fields": ("rating_average", "rating_count", "created_at", "updated_at"),
            },
        ),
    )


@admin.register(Service)
class ServiceAdmin(PromotionAdminMixin, admin.ModelAdmin):
    list_display = (
        "name",
        "store",
        "category",
        "starting_price",
        "price_cut",
        "is_available",
        "is_featured",
        "deal_status",
        "created_at",
    )
    list_filter = (
        "is_available",
        "is_featured",
        *PromotionAdminMixin.promotion_list_filter,
        "category",
        "store",
    )
    search_fields = ("name", "description", "store__name")
    prepopulated_fields = {"slug": ("name",)}
    readonly_fields = ("created_at", "updated_at")
    list_editable = ("is_available", "is_featured")
    date_hierarchy = "created_at"

    fieldsets: Any = (
        (
            None,
            {
                "fields": ("store", "name", "slug", "category", "description", "image"),
            },
        ),
        (
            "Pricing & Availability",
            {
                "fields": ("starting_price", "price_cut", "is_available", "is_featured"),
            },
        ),
        PromotionAdminMixin.promotion_fieldset,
        (
            "Timestamps",
            {
                "classes": ("collapse",),
                "fields": ("created_at", "updated_at"),
            },
        ),
    )