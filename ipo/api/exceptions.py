import logging

from django.http import Http404
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import exception_handler

from ipo.services.exceptions import DomainError

logger = logging.getLogger("ipo.api")


def _error(code, message, http_status, details=None):
    return Response(
        {"success": False, "error": {"code": code, "message": message, "details": details or {}}},
        status=http_status,
    )


def envelope_exception_handler(exc, context):
    """Render every API error as {"success": false, "error": {code, message, details}}."""
    if isinstance(exc, DomainError):
        details = {exc.field: [exc.message]} if exc.field else {}
        return _error(exc.code, exc.message, exc.status_code, details)

    if isinstance(exc, Http404):
        exc = exceptions.NotFound()

    response = exception_handler(exc, context)
    if response is None:
        logger.exception("Unhandled API error", exc_info=exc)
        return _error("server_error", "An unexpected error occurred.", status.HTTP_500_INTERNAL_SERVER_ERROR)

    if isinstance(exc, exceptions.ValidationError):
        details = response.data if isinstance(response.data, dict) else {"non_field_errors": response.data}
        return _error("validation_error", "Request validation failed.", response.status_code, details)

    detail = response.data.get("detail", str(exc)) if isinstance(response.data, dict) else str(exc)
    code = getattr(exc, "default_code", "error")
    if hasattr(detail, "code"):
        code = detail.code
    err = _error(code, str(detail), response.status_code)
    # Keep headers such as Retry-After and WWW-Authenticate.
    for key, value in response.items():
        err[key] = value
    return err
