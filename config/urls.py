from django.urls import path

from bot import views

urlpatterns = [
    path("health", views.health),
    path("bookings", views.bookings),
    path("webhook", views.webhook),
]
