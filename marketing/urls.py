from django.urls import path
from .views import advertisement_detail, advertisement_list

app_name = "marketing"
urlpatterns = [
    # Advertisement URLs
    path('ads/', advertisement_list, name='advertisement-list'),
    path('ads/<slug:slug>/', advertisement_detail, name='advertisement-detail'),
]