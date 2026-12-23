"""Placing, withdrawing and summarising IPO bids."""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from ipo.models import IPO, RETAIL_MAX_APPLICATION, Investor, InvestorCategory, Subscription

from .exceptions import ConflictError, DomainError


def place_bid(*, ipo: IPO, investor: Investor, lots: int, bid_price: Decimal, today=None) -> Subscription:
    if not ipo.is_accepting_bids(today):
        raise DomainError(f"{ipo.symbol} is not accepting bids.", code="ipo_not_open", field="ipo")
    if lots < 1:
        raise DomainError("At least one lot is required.", code="invalid_lots", field="lots")
    if not (ipo.price_band_low <= bid_price <= ipo.price_band_high):
        raise DomainError(
            f"Bid price must be within the price band {ipo.price_band_low}-{ipo.price_band_high}.",
            code="bid_outside_price_band",
            field="bid_price",
        )

    shares = lots * ipo.lot_size
    amount = (bid_price * shares).quantize(Decimal("0.01"))
    category = investor.category

    if category == InvestorCategory.RETAIL and amount > RETAIL_MAX_APPLICATION:
        raise DomainError(
            f"Retail applications cannot exceed ₹{RETAIL_MAX_APPLICATION:,.0f}.",
            code="retail_limit_exceeded",
            field="lots",
        )
    if category == InvestorCategory.HNI and amount <= RETAIL_MAX_APPLICATION:
        raise DomainError(
            f"HNI applications must exceed ₹{RETAIL_MAX_APPLICATION:,.0f}.",
            code="hni_minimum_not_met",
            field="lots",
        )
    max_shares = ipo.reserved_shares(category)
    if shares > max_shares:
        raise DomainError(
            f"Cannot apply for more than the {max_shares} shares reserved for {category}.",
            code="exceeds_category_quota",
            field="lots",
        )

    try:
        with transaction.atomic():
            return Subscription.objects.create(
                ipo=ipo,
                investor=investor,
                category=category,
                lots=lots,
                shares_applied=shares,
                bid_price=bid_price,
                amount=amount,
            )
    except IntegrityError as exc:
        raise ConflictError(
            "This investor already has an active bid for this IPO.", code="duplicate_bid"
        ) from exc


def withdraw_bid(subscription: Subscription, today=None) -> Subscription:
    if subscription.status != Subscription.Status.PENDING:
        raise DomainError("Only pending bids can be withdrawn.", code="not_withdrawable")
    if not subscription.ipo.is_accepting_bids(today):
        raise DomainError("Bids can only be withdrawn while the IPO is open.", code="ipo_not_open")
    subscription.status = Subscription.Status.WITHDRAWN
    subscription.refund_amount = subscription.amount
    subscription.save(update_fields=["status", "refund_amount", "updated_at"])
    return subscription


def subscription_status(ipo: IPO) -> dict:
    """Category-wise demand vs reserved shares, computed in a single GROUP BY query."""
    rows = (
        Subscription.objects.filter(ipo=ipo)
        .exclude(status=Subscription.Status.WITHDRAWN)
        .values("category")
        .annotate(applications=Count("id"), shares_bid=Sum("shares_applied"))
    )
    by_category = {r["category"]: r for r in rows}

    categories = []
    total_bid = 0
    total_reserved = 0
    for cat in InvestorCategory:
        reserved = ipo.reserved_shares(cat)
        row = by_category.get(cat.value, {})
        bid = row.get("shares_bid") or 0
        total_bid += bid
        total_reserved += reserved
        categories.append(
            {
                "category": cat.value,
                "shares_reserved": reserved,
                "shares_bid": bid,
                "applications": row.get("applications", 0),
                "times_subscribed": round(bid / reserved, 2) if reserved else None,
            }
        )
    return {
        "ipo_id": ipo.id,
        "symbol": ipo.symbol,
        "status": ipo.status,
        "as_of": timezone.now(),
        "categories": categories,
        "overall_times_subscribed": round(total_bid / total_reserved, 2) if total_reserved else None,
    }


def subscription_totals_annotation():
    """Annotations for IPO querysets so list views avoid one aggregate query per row."""
    active = ~Q(subscriptions__status=Subscription.Status.WITHDRAWN)
    return {
        "application_count": Count("subscriptions", filter=active),
        "shares_bid": Sum("subscriptions__shares_applied", filter=active),
    }
