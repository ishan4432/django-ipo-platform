from rest_framework.permissions import SAFE_METHODS, BasePermission


class IsStaffOrReadOnly(BasePermission):
    def has_permission(self, request, view):
        return request.method in SAFE_METHODS or bool(request.user and request.user.is_staff)


def is_staff(request) -> bool:
    return bool(request.user and request.user.is_authenticated and request.user.is_staff)
