
from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views


router = DefaultRouter()

router.register("ipos", views.IPOViewSet, basename="ipo")
router.register("investors", views.InvestorViewSet, basename="investor")
router.register("subscriptions", views.SubscriptionViewSet, basename="subscription")


urlpatterns = [
    path("health/", views.health, name="health"),
    path("auth/register/", views.register, name="register"),
    path("", include(router.urls)),
]
