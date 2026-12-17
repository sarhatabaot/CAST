from django.contrib.auth.decorators import login_required, user_passes_test
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache

from cast import health, metrics

from cast.external_api_status import (
    get_external_api_status_snapshot,
    refresh_external_api_status,
)


@login_required
@user_passes_test(lambda user: user.is_superuser)
def external_api_status_view(request):
    if request.method == "POST":
        snapshot = refresh_external_api_status()
    else:
        snapshot = get_external_api_status_snapshot()
        if snapshot is None:
            snapshot = refresh_external_api_status()

    return render(
        request,
        "external_api_status.html",
        {
            "status_snapshot": snapshot,
            "services": snapshot.get("services", []) if snapshot else [],
        },
    )


# Open to anyone, like the rest of the read-only site: counts and ages only.
@never_cache
def health_view(request):
    """200 when CAST is working, 503 when not; the JSON says which check failed."""
    report = health.get_report()
    return JsonResponse(report, status=200 if report["ok"] else 503)


@never_cache
def health_metrics_view(request):
    """For Prometheus, which asks CAST directly. Requests through the proxy get a 404."""
    if "X-Forwarded-For" in request.headers:
        raise Http404
    return HttpResponse(
        health.to_prometheus(health.get_report()) + metrics.to_prometheus(),
        content_type="text/plain; version=0.0.4",
    )
