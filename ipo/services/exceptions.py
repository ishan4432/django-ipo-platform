class DomainError(Exception):
    """A business rule was violated. Rendered as HTTP 400/409 by the API layer."""

    code = "business_rule_violation"
    status_code = 400

    def __init__(self, message, *, code=None, field=None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.field = field


class ConflictError(DomainError):
    code = "conflict"
    status_code = 409
