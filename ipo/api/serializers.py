
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import validate_password
from django.db import transaction

from rest_framework import serializers

from ipo.models import IPO, Investor, Subscription


User = get_user_model()


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(
        write_only=True,
        validators=[validate_password],
        style={"input_type": "password"},
    )

    class Meta:
        model = User
        fields = ["id", "username", "email", "password"]
        read_only_fields = ["id"]

    @transaction.atomic
    def create(self, validated_data):
        password = validated_data.pop("password")

        user = User.objects.create_user(
            password=password,
            **validated_data,
        )

        investor_group, _ = Group.objects.get_or_create(
            name="Investor"
        )
        user.groups.add(investor_group)

        return user


class UppercaseFieldsMixin:
    """Uppercases listed fields before field validators run."""

    uppercase_fields: tuple[str, ...] = ()

    def to_internal_value(self, data):
        if hasattr(data, "copy"):
            data = data.copy()
            for name in self.uppercase_fields:
                if isinstance(data.get(name), str):
                    data[name] = data[name].strip().upper()
        return super().to_internal_value(data)


class IPOSerializer(UppercaseFieldsMixin, serializers.ModelSerializer):
    uppercase_fields = ("symbol",)

    VALIDATED_TOGETHER = (
        "price_band_low",
        "price_band_high",
        "open_date",
        "close_date",
        "allotment_date",
        "listing_date",
        "retail_quota_pct",
        "hni_quota_pct",
        "qib_quota_pct",
        "total_shares",
        "lot_size",
    )

    application_count = serializers.IntegerField(read_only=True, default=0)
    shares_bid = serializers.IntegerField(read_only=True, default=0, allow_null=True)
    min_investment = serializers.SerializerMethodField()

    class Meta:
        model = IPO
        fields = [
            "id", "company_name", "symbol", "sector", "exchange", "issue_type",
            "price_band_low", "price_band_high", "lot_size", "total_shares",
            "min_investment", "retail_quota_pct", "hni_quota_pct", "qib_quota_pct",
            "open_date", "close_date", "allotment_date", "listing_date",
            "status", "final_issue_price", "listing_price",
            "application_count", "shares_bid", "created_at", "updated_at",
        ]
        read_only_fields = [
            "status", "allotment_date", "final_issue_price",
            "created_at", "updated_at",
        ]

    def get_min_investment(self, obj) -> str:
        return str(
            (obj.price_band_high * obj.lot_size).quantize(Decimal("0.01"))
        )

    def validate(self, attrs):
        merged = (
            {
                field: getattr(self.instance, field)
                for field in self.VALIDATED_TOGETHER
            }
            if self.instance else {}
        )
        merged.update(attrs)

        errors = {}

        if (
            merged.get("price_band_high") is not None
            and merged.get("price_band_low") is not None
            and merged["price_band_high"] < merged["price_band_low"]
        ):
            errors["price_band_high"] = [
                "Upper price band must be >= lower price band."
            ]

        if (
            merged.get("open_date")
            and merged.get("close_date")
            and merged["close_date"] < merged["open_date"]
        ):
            errors["close_date"] = [
                "Close date must be on or after open date."
            ]

        for name in ("allotment_date", "listing_date"):
            if (
                merged.get(name)
                and merged.get("close_date")
                and merged[name] < merged["close_date"]
            ):
                errors[name] = [
                    f"{name.replace('_', ' ').capitalize()} must be after the close date."
                ]

        quotas = [
            merged.get(
                field,
                IPO._meta.get_field(field).default,
            )
            for field in (
                "retail_quota_pct",
                "hni_quota_pct",
                "qib_quota_pct",
            )
        ]

        if sum(quotas) != 100:
            errors["non_field_errors"] = [
                "Retail, HNI and QIB quotas must add up to 100."
            ]

        if (
            merged.get("total_shares")
            and merged.get("lot_size")
            and merged["total_shares"] < merged["lot_size"]
        ):
            errors["total_shares"] = [
                "Total shares must be at least one lot."
            ]

        if errors:
            raise serializers.ValidationError(errors)

        return attrs


class InvestorSerializer(UppercaseFieldsMixin, serializers.ModelSerializer):
    uppercase_fields = ("pan",)

    class Meta:
        model = Investor
        fields = ["id", "name", "pan", "email", "category", "created_at"]
        read_only_fields = ["created_at"]


class IPOSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = IPO
        fields = ["id", "symbol", "company_name", "status", "lot_size"]


class InvestorSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Investor
        fields = ["id", "name", "pan"]


class SubscriptionSerializer(serializers.ModelSerializer):
    ipo = IPOSummarySerializer(read_only=True)
    investor = InvestorSummarySerializer(read_only=True)

    class Meta:
        model = Subscription
        fields = [
            "id", "ipo", "investor", "category", "lots",
            "shares_applied", "bid_price", "amount", "status",
            "shares_allotted", "refund_amount", "created_at", "updated_at",
        ]
        read_only_fields = fields


class SubscriptionCreateSerializer(serializers.Serializer):
    ipo = serializers.PrimaryKeyRelatedField(queryset=IPO.objects.all())

    investor = serializers.PrimaryKeyRelatedField(
        queryset=Investor.objects.all(),
        required=False,
        help_text="Staff only. Other users always bid as their own investor profile.",
    )

    lots = serializers.IntegerField(min_value=1, max_value=100_000)

    bid_price = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"),
    )


class AllotmentRequestSerializer(serializers.Serializer):
    seed = serializers.IntegerField(
        required=False,
        min_value=0,
        help_text="Fixes the lottery for reproducibility.",
    )

    final_issue_price = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        required=False,
    )


class AllotmentStatusSerializer(serializers.ModelSerializer):
    """Public allotment lookup by PAN."""

    symbol = serializers.CharField(source="ipo.symbol")
    investor_name = serializers.CharField(source="investor.name")

    class Meta:
        model = Subscription
        fields = [
            "symbol",
            "investor_name",
            "category",
            "lots",
            "shares_applied",
            "status",
            "shares_allotted",
            "refund_amount",
        ]
