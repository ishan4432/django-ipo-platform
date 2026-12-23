import logging
import time

from django.conf import settings

logger = logging.getLogger("ipo.performance")


class RequestTimingMiddleware:
    """Adds an X-Response-Time-Ms header and logs slow requests."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = time.perf_counter()
        response = self.get_response(request)
        elapsed_ms = (time.perf_counter() - start) * 1000
        response["X-Response-Time-Ms"] = f"{elapsed_ms:.1f}"
        if elapsed_ms > settings.SLOW_REQUEST_MS:
            logger.warning("Slow request %s %s took %.0f ms", request.method, request.path, elapsed_ms)
        return response
