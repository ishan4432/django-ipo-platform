import itertools
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from ipo.models import IPO, Investor, InvestorCategory, Subscription

_seq = itertools.count(1)


def make_ipo(**overrides) -> IPO:
    n = next(_seq)
    today = timezone.localdate()
    data = dict(
        company_name=f"Test Co {n}",
        symbol=f"TEST{n}",
        sector="Fintech",
        price_band_low=Decimal("95"),
        price_band_high=Decimal("100"),
        lot_size=100,  # one lot = ₹10,000 at the upper band
        total_shares=100_000,
        open_date=today - timedelta(days=1),
        close_date=today + timedelta(days=1),
        status=IPO.Status.OPEN,
    )
    data.update(overrides)
    return IPO.objects.create(**data)


def make_investor(category=InvestorCategory.RETAIL, user=None, **overrides) -> Investor:
    n = next(_seq)
    letters = "".join(chr(65 + (n // 26**i) % 26) for i in range(5))
    data = dict(name=f"Investor {n}", pan=f"{letters}{n % 10000:04d}Z", email=f"i{n}@example.com", category=category, user=user)
    data.update(overrides)
    return Investor.objects.create(**data)


def make_bid(ipo, investor, lots=1, bid_price=None, status=Subscription.Status.PENDING) -> Subscription:
    price = bid_price if bid_price is not None else ipo.price_band_high
    shares = lots * ipo.lot_size
    return Subscription.objects.create(
        ipo=ipo,
        investor=investor,
        category=investor.category,
        lots=lots,
        shares_applied=shares,
        bid_price=price,
        amount=price * shares,
        status=status,
    )
