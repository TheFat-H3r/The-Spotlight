from django.conf import settings

from .views import (
    category_items_view, global_search, home, ContactView, about, faq, one_time_deals, privacy, report, submit_complaint, submit_store_review, terms,
    product_list, product_detail,
    service_list, service_detail, store_list, store_detail, flash_sale,
    custom_401, custom_408, custom_429, custom_503,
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
    path('search/', global_search, name='global_search'),
    path('products/', product_list, name='product_list'),
    path('products/<slug:slug>/', product_detail, name='product_detail'),
    path("categories/", category_items_view, name="categories"),
    path("categories/<slug:category_slug>/", category_items_view, name="category_detail"),
    path('services/', service_list, name='service_list'),
    path('services/<slug:store_slug>/<slug:service_slug>/', service_detail, name='service_detail'),
    path('stores/', store_list, name='store_list'),
    path('stores/<slug:slug>/', store_detail, name='store_detail'),
    path('stores/<slug:slug>/reviews/new/', submit_store_review, name="submit-review"),
    path('flash-sale/', flash_sale, name='flash_sale'),
    path('one-time-deals/', one_time_deals, name='one_time_deals'),
    
    # errors pages
    path('401/', custom_401, name='401'),
    path('408/', custom_408, name='408'),
    path('429/', custom_429, name='429'),
    path('503/', custom_503, name='503'),

]
