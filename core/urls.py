from django.conf import settings

from .views import (
    category_items_view, home, ContactView, about, faq, one_time_deals, preview_401, preview_403, preview_404, preview_408, preview_429, preview_500, preview_503, privacy, report, submit_complaint, terms,
    product_list, product_detail,
    service_list, service_detail, store_list, store_detail, flash_sale
)

from django.urls import path

app_name = 'core'

urlpatterns = [
    
    # Main & Static Pages
    path('', home, name='home'),
    path('about/', about, name='about'),
    path('contact/', ContactView.as_view(), name='contact'),
    path('support/', submit_complaint, name='support'),
    path('faq/', faq, name='faq'),
    path('report/<slug:slug>/<slug:store>', report, name='report'),
    path('privacy-policy/', privacy, name='privacy'),
    path('terms-of-service/', terms, name='terms'),


    # Catalog: Products, Services & Stores
    path('products/', product_list, name='product_list'),
    path('products/<slug:slug>/', product_detail, name='product_detail'),
    path("categories/", category_items_view, name="categories"),
    path("categories/<slug:category_slug>/", category_items_view, name="category_detail"),
    path('services/', service_list, name='service_list'),
    path('services/<slug:store_slug>/<slug:service_slug>/', service_detail, name='service_detail'),
    path('stores/', store_list, name='store_list'),
    path('stores/<slug:slug>/', store_detail, name='store_detail'),
    path('flash-sale/', flash_sale, name='flash_sale'),
    path('one-time-deals/', one_time_deals, name='one_time_deals'),

]
if settings.DEBUG:
    urlpatterns += [
        path("preview/401/", preview_401, name="preview_401"),
        path("preview/403/", preview_403, name="preview_403"),
        path("preview/404/", preview_404, name="preview_404"),
        path("preview/408/", preview_408, name="preview_408"),
        path("preview/429/", preview_429, name="preview_429"),
        path("preview/500/", preview_500, name="preview_500"),
        path("preview/503/", preview_503, name="preview_503"),
    ]