from .views import (
    category_items_view, home, about, contact, faq, privacy, report, submit_complaint, terms,
    product_list, product_detail,
    service_list, service_detail, store_list, store_detail, flash_sale,
)

from django.urls import path

app_name = 'core'

urlpatterns = [
    
    # Main & Static Pages
    path('', home, name='home'),
    path('about/', about, name='about'),
    path('contact/', contact, name='contact'),
    path('support/', submit_complaint, name='support'),
    path('faq/', faq, name='faq'),
    path('report/<slug:slug>/<slug:store>', report, name='report'),
    path('privacy-policy/', privacy, name='privacy'),
    path('terms-of-service/', terms, name='terms'),
    path('community-guidelines/', terms, name='community-guidelines'),


    # Catalog: Products, Services & Stores
    path('flash-sales/', product_list, name='flash_sale_list'),
    path('products/', product_list, name='product_list'),
    path('products/<slug:slug>/', product_detail, name='product_detail'),
    path("categories/", category_items_view, name="categories"),
    path("categories/<slug:category_slug>/", category_items_view, name="category_detail"),
    path('services/', service_list, name='service_list'),
    path('services/<slug:store_slug>/<slug:service_slug>/', service_detail, name='service_detail'),
    path('stores/', store_list, name='store_list'),
    path('stores/<slug:slug>/', store_detail, name='store_detail'),
    path('flash-sale/', flash_sale, name='flash_sale'),

]