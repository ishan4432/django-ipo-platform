
from dataclasses import asdict

from django.db import connection
from django.shortcuts import get_object_or_404

from django_filters.rest_framework import DjangoFilterBackend

from rest_framework import mixins, status, viewsets
from rest_framework.decorators import (
    action,
    api_view,
    permission_classes,
    throttle_classes,
)
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAdminUser, IsAuthenticated
from rest_framework.response import Response

from ipo.models import IPO, Investor, Subscription
from ipo.services import allotment, subscriptions
from ipo.services.exceptions import DomainError

from .filters import IPOFilter, SubscriptionFilter
from .pagination import SubscriptionCursorPagination
from .permissions import IsStaffOrReadOnly, is_staff
from .serializers import (
    AllotmentRequestSerializer,
    AllotmentStatusSerializer,
    InvestorSerializer,
    IPOSerializer,
    RegisterSerializer,
    SubscriptionCreateSerializer,
    SubscriptionSerializer,
)


@api_view(["POST"])
@permission_classes([AllowAny])
def register(request):
    """Register a new investor account."""
    serializer = RegisterSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    user = serializer.save()

    return Response(
        {
            "message": "Registration successful.",
            "user": {
                "id": user.id,
                "username": user.username,
                "email": user.email,
                "role": "Investor",
            },
        },
        status=status.HTTP_201_CREATED,
    )


class IPOViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """IPO listings. Anyone can read; staff can create and edit."""

    serializer_class = IPOSerializer
    permission_classes = [IsStaffOrReadOnly]
    filterset_class = IPOFilter
    search_fields = ["company_name", "symbol"]
    ordering_fields = [
        "open_date",
        "close_date",
        "price_band_high",
        "application_count",
    ]
    ordering = ["-open_date", "id"]

    def get_queryset(self):
        qs = IPO.objects.all()

        if self.action in ("list", "retrieve"):
            qs = qs.annotate(
                **subscriptions.subscription_totals_annotation()
            )

        return qs

    @action(detail=True, methods=["get"], url_path="subscription-status")
    def subscription_status(self, request, pk=None):
        ipo = get_object_or_404(IPO, pk=pk)
        return Response(subscriptions.subscription_status(ipo))

    @action(detail=True, methods=["post"], permission_classes=[IsAdminUser])
    def allot(self, request, pk=None):
        get_object_or_404(IPO, pk=pk)

        params = AllotmentRequestSerializer(data=request.data)
        params.is_valid(raise_exception=True)

        result = allotment.process_allotment(
            int(pk),
            **params.validated_data,
        )

        payload = asdict(result)
        payload["total_shares_allotted"] = result.total_shares_allotted

        return Response(payload, status=status.HTTP_200_OK)

    @action(
        detail=True,
        methods=["get"],
        url_path="allotment-status",
        permission_classes=[AllowAny],
    )
    def allotment_status(self, request, pk=None):
        """Public allotment lookup by PAN."""
        ipo = get_object_or_404(IPO, pk=pk)

        pan = (request.query_params.get("pan") or "").strip().upper()

        if not pan:
            raise ValidationError(
                {"pan": ["This query parameter is required."]}
            )

        if ipo.status not in (IPO.Status.ALLOTTED, IPO.Status.LISTED):
            raise DomainError(
                "Allotment has not been finalised for this IPO yet.",
                code="allotment_pending",
            )

        bids = (
            Subscription.objects.filter(ipo=ipo, investor__pan=pan)
            .exclude(status=Subscription.Status.WITHDRAWN)
            .select_related("ipo", "investor")
        )

        return Response(
            AllotmentStatusSerializer(bids, many=True).data
        )


class InvestorViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """Staff manage all investors; users manage their own profile."""

    serializer_class = InvestorSerializer
    permission_classes = [IsAuthenticated]
    search_fields = ["name", "pan", "email"]
    filterset_fields = ["category"]
    ordering_fields = ["id", "name", "created_at"]

    def get_queryset(self):
        if is_staff(self.request):
            return Investor.objects.all()

        return Investor.objects.filter(user=self.request.user)

    def create(self, request, *args, **kwargs):
        if not is_staff(request):
            raise PermissionDenied(
                "Use /api/investors/me/ to create your own profile."
            )

        return super().create(request, *args, **kwargs)

    @action(detail=False, methods=["get", "post"])
    def me(self, request):
        profile = Investor.objects.filter(user=request.user).first()

        if request.method == "GET":
            if profile is None:
                raise DomainError(
                    "You have no investor profile yet.",
                    code="no_investor_profile",
                )

            return Response(InvestorSerializer(profile).data)

        if profile is not None:
            raise DomainError(
                "Investor profile already exists.",
                code="profile_exists",
            )

        serializer = InvestorSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(user=request.user)

        return Response(
            serializer.data,
            status=status.HTTP_201_CREATED,
        )


class SubscriptionViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    viewsets.GenericViewSet,
):
    """Staff see all bids; regular users see and place their own bids."""

    permission_classes = [IsAuthenticated]
    filterset_class = SubscriptionFilter
    pagination_class = SubscriptionCursorPagination
    filter_backends = [DjangoFilterBackend]

    def get_queryset(self):
        qs = Subscription.objects.select_related("ipo", "investor")

        if not is_staff(self.request):
            qs = qs.filter(investor__user=self.request.user)

        return qs

    def get_serializer_class(self):
        if self.action == "create":
            return SubscriptionCreateSerializer

        return SubscriptionSerializer

    def create(self, request, *args, **kwargs):
        serializer = SubscriptionCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data

        if is_staff(request) and data.get("investor"):
            investor = data["investor"]
        else:
            investor = Investor.objects.filter(
                user=request.user
            ).first()

            if investor is None:
                raise DomainError(
                    "Create an investor profile before bidding.",
                    code="no_investor_profile",
                )

        sub = subscriptions.place_bid(
            ipo=data["ipo"],
            investor=investor,
            lots=data["lots"],
            bid_price=data["bid_price"],
        )

        sub = Subscription.objects.select_related(
            "ipo",
            "investor",
        ).get(pk=sub.pk)

        return Response(
            SubscriptionSerializer(sub).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=True, methods=["post"])
    def withdraw(self, request, pk=None):
        sub = self.get_object()
        subscriptions.withdraw_bid(sub)

        return Response(SubscriptionSerializer(sub).data)


@api_view(["GET"])
@permission_classes([AllowAny])
@throttle_classes([])
def health(request):
    """Liveness and database check."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")

        return Response(
            {"status": "ok", "database": "ok"}
        )

    except Exception:
        return Response(
            {
                "status": "degraded",
                "database": "unavailable",
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
