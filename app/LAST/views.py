import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render

from .utils import current_observing_night, plot_fields

logger = logging.getLogger(__name__)

# plot_observed_fields redraws the current night's plot every 5 minutes. Only if it is older than
# this, because that isn't running, is it drawn on request.
CURRENT_NIGHT_MAX_AGE = 900  # seconds

# pyplot isn't thread-safe, and the web workers are threaded
_drawing = threading.Lock()


def _parse_night(night):
    try:
        # strftime again: strptime also takes 2026-3-2, and the night becomes a file name
        if datetime.strptime(night, '%Y-%m-%d').strftime('%Y-%m-%d') == night:
            return night
    except ValueError:
        pass
    raise Http404("Invalid night (expected YYYY-MM-DD).")


def _plot_file(night):
    return os.path.join(settings.MEDIA_ROOT, "LAST", "plots", f"{night}.png")


def _needs_drawing(night):
    try:
        drawn_at = os.path.getmtime(_plot_file(night))
    except FileNotFoundError:
        return True
    if night >= current_observing_night():
        return time.time() - drawn_at > CURRENT_NIGHT_MAX_AGE
    # A past night is final, unless it was last drawn before it ended (sunrise is 03-05 UTC)
    night_end = datetime.strptime(night, '%Y-%m-%d').replace(tzinfo=timezone.utc) + timedelta(days=1, hours=6)
    return drawn_at < night_end.timestamp()


def _plot_url(night):
    """URL of the plot as it is now, or None. Changes with the plot, so browsers don't show an old one."""
    try:
        version = int(os.path.getmtime(_plot_file(night)))
    except FileNotFoundError:
        return None
    return f"{settings.MEDIA_URL}LAST/plots/{night}.png?v={version}"


@login_required
def observed_fields_plot_view(request, night=None):
    """The page. Never draws: if the plot isn't ready, the page asks for observed_fields_image."""
    # Allow ?night=YYYY-MM-DD to override the path variable
    night = _parse_night(request.GET.get('night') or night or current_observing_night())
    night_date = datetime.strptime(night, '%Y-%m-%d').date()
    context = {
        'plot_url': _plot_url(night),
        'needs_drawing': _needs_drawing(night),
        'night': night,
        'prev_night': (night_date - timedelta(days=1)).isoformat(),
        'next_night': (night_date + timedelta(days=1)).isoformat(),
    }
    return render(request, 'observed_fields_plot.html', context)


@login_required
def observed_fields_image(request, night):
    """The plot as an HTML fragment, drawn first if needed."""
    night = _parse_night(night)
    failed = False
    with _drawing:
        # Checked again: another request may have just drawn it
        if _needs_drawing(night):
            try:
                plot_fields(date_str=night)
            except Exception:
                logger.exception(f"Failed to draw the observed fields of {night}")
                failed = True
    context = {'plot_url': _plot_url(night), 'night': night, 'failed': failed}
    return render(request, 'partials/observed_fields_image.html', context)
