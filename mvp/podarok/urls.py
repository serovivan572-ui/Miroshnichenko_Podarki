from django.urls import path

from . import views

urlpatterns = [
    path("", views.index),
    path("healthz", views.health),
    path("api/state", views.state),
    path("api/auth/<slug:action>", views.authentication),
    path("api/change", views.change),
    path("api/contact/<uuid:contact_id>/photo", views.contact_photo),
]
