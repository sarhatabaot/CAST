from django.urls import path

from cast import views


urlpatterns = [
    path("external-api-status/", views.external_api_status_view, name="external-api-status"),
    path("health/", views.health_view, name="health"),
    path("health/metrics", views.health_metrics_view, name="health-metrics"),
]
