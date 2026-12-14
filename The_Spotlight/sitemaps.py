from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from marketing.models import Advertisement, Announcement
from stores.models import Category, Product, Service, Store

class StaticViewSitemap(Sitemap):
    changefreq = "weekly"
    protocol = "https"

    def items(self):
        return [
            "home",
            "product_list",
            "service_list",
            "store_list",
            "categories",
            "flash_sale_list",
            "advertisement-list",
            "announcement-list",
            "become_vendor",
            "about",
            "contact",
            "support",
            "faq",
            "privacy",
            "terms",
            "guidelines",
        ]

    def location(self, item):
        return reverse(item)

    def priority(self, item):
        if item == "home":
            return 1.0
        if item in ("product_list", "service_list", "store_list", "categories", "flash_sale_list"):
            return 0.9
        return 0.5


class ProductSitemap(Sitemap):
    changefreq = "daily"
    priority = 0.8
    protocol = "https"

    def items(self):
        return Product.objects.all()

    def lastmod(self, item):
        return getattr(item, "updated_at", None)

    def location(self, item):
        return reverse("product_detail", kwargs={"slug": item.slug})


class CategorySitemap(Sitemap):
    changefreq = "weekly"
    priority = 0.7
    protocol = "https"

    def items(self):
        return Category.objects.all()

    def location(self, item):
        return reverse("category_detail", kwargs={"category_slug": item.slug})


class ServiceSitemap(Sitemap):
    changefreq = "weekly"
    priority = 0.8
    protocol = "https"

    def items(self):
        return Service.objects.all()

    def lastmod(self, item):
        return getattr(item, "updated_at", None)

    def location(self, item):
        return reverse("service_detail", kwargs={"slug": item.slug})


class StoreSitemap(Sitemap):
    changefreq = "weekly"
    priority = 0.8
    protocol = "https"

    def items(self):
        return Store.objects.all()

    def lastmod(self, item):
        return getattr(item, "updated_at", None)

    def location(self, item):
        return reverse("store_detail", kwargs={"slug": item.slug})


class AdvertisementSitemap(Sitemap):
    changefreq = "daily"
    priority = 0.6
    protocol = "https"

    def items(self):
        return Advertisement.objects.all()

    def location(self, item):
        return reverse("advertisement-detail", kwargs={"slug": item.slug})


class AnnouncementSitemap(Sitemap):
    changefreq = "weekly"
    priority = 0.6
    protocol = "https"

    def items(self):
        return Announcement.objects.all()

    def location(self, item):
        return reverse("announcement-detail", kwargs={"slug": item.slug})