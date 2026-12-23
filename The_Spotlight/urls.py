from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.http import HttpResponse
from django.urls import include, path
from django.conf.urls.static import static
from The_Spotlight import settings
from The_Spotlight.sitemaps import (
    StaticViewSitemap,
    ProductSitemap,
    CategorySitemap,
    ServiceSitemap,
    StoreSitemap,
    AdvertisementSitemap,
    AnnouncementSitemap,
)
sitemaps = {
    "static": StaticViewSitemap,
    "products": ProductSitemap,
    "categories": CategorySitemap,
    "services": ServiceSitemap,
    "stores": StoreSitemap,
    "ads": AdvertisementSitemap,
    "announcements": AnnouncementSitemap,
}


def robots_txt(request):
    lines = [
        "User-agent: *",
        "Disallow: /admin/",
        "Disallow: /portal/",
        "Disallow: /shopkeeper/",
        "Disallow: /vendor/",
        "Disallow: /cart/",
        "Disallow: /checkout/",
        "Disallow: /my-orders/",
        "Disallow: /my-bookings/",
        "Disallow: /profile/",
        "Disallow: /user-settings/",
        "Disallow: /password-reset/",
        "Disallow: /verify/",
        "Disallow: /report/",
        "Sitemap: https://aluspotlight.com/sitemap.xml",
    ]
    return HttpResponse("\n".join(lines), content_type="text/plain")

urlpatterns = [
    path('', include('core.urls')),
    path('admin/', admin.site.urls),
    path('portal/', include('operations.urls')),
    path('', include('accounts.urls')),
    path("auth/", include("allauth.urls")),
    path('', include('transactions.urls')),
    path('', include('marketing.urls')),
    path('shopkeeper/', include('shopkeeper.urls')),

    path("sitemap.xml", sitemap, {"sitemaps": sitemaps}, name="django.contrib.sitemaps.views.sitemap"),
    path("robots.txt", robots_txt, name="robots_txt"),
]

handler403 = 'The_Spotlight.views.custom_403'
handler404 = 'The_Spotlight.views.custom_404'
handler500 = 'The_Spotlight.views.custom_500'


if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)