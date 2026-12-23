"""Allotment processing.

Rules, simplified from SEBI's ICDR regulations:

* Each category (RETAIL / HNI / QIB) is allotted independently from its reserved quota.
* If a category is undersubscribed, every valid bid is allotted in full.
* RETAIL and HNI, when oversubscribed, use the minimum-application-lot rule:
  if there are fewer lots than applicants, a lottery picks who gets one lot;
  otherwise everyone gets one lot and the rest is shared proportionally.
* QIB, when oversubscribed, is allotted proportionally.
* Proportional rounding leftovers are handed out one lot at a time by lottery.
* Bids below the final issue price are rejected and fully refunded.

Unsubscribed quota is not spilled over to other categories.
"""

import logging
import random
import secrets
from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from ipo.models import IPO, InvestorCategory, Subscription

from .exceptions import DomainError

logger = logging.getLogger(__name__)

MIN_LOT_CATEGORIES = {InvestorCategory.RETAIL, InvestorCategory.HNI}


def distribute_lots(demands: list[int], available: int, rng: random.Random, *, min_lot_lottery: bool) -> list[int]:
    """Split `available` lots across bids demanding `demands` lots each.

    Never allots more than a bid asked for, and never more than `available` in total.
    """
    n = len(demands)
    if n == 0 or available <= 0:
        return [0] * n
    if sum(demands) <= available:
        return list(demands)

    alloc = [0] * n
    remaining = list(demands)

    if min_lot_lottery:
        if available < n:
            for i in rng.sample(range(n), available):
                alloc[i] = 1
            return alloc
        alloc = [1] * n
        remaining = [d - 1 for d in demands]
        available -= n

    remaining_total = sum(remaining)
    if available == 0 or remaining_total == 0:
        return alloc

    distributed = 0
    for i, r in enumerate(remaining):
        share = r * available // remaining_total
        alloc[i] += share
        distributed += share
    leftover = available - distributed

    # Floors lose less than one lot per bid with a fractional share, so every
    # leftover lot has a distinct bid with unmet demand to go to.
    unmet = [i for i in range(n) if alloc[i] < demands[i]]
    rng.shuffle(unmet)
    for i in unmet[:leftover]:
        alloc[i] += 1
    return alloc


@dataclass
class CategoryResult:
    category: str
    shares_reserved: int
    shares_bid: int
    shares_allotted: int
    applications: int
    successful_applications: int
    rejected_below_issue_price: int


@dataclass
class AllotmentResult:
    ipo_id: int
    issue_price: Decimal
    seed: int
    categories: list[CategoryResult] = field(default_factory=list)

    @property
    def total_shares_allotted(self) -> int:
        return sum(c.shares_allotted for c in self.categories)


def process_allotment(ipo_id: int, *, seed: int | None = None, final_issue_price: Decimal | None = None) -> AllotmentResult:
    seed = seed if seed is not None else secrets.randbits(32)
    rng = random.Random(seed)

    with transaction.atomic():
        # Lock the IPO so two concurrent requests cannot allot it twice.
        ipo = IPO.objects.select_for_update().get(pk=ipo_id)
        if ipo.status != IPO.Status.CLOSED:
            raise DomainError(
                f"Allotment requires a CLOSED IPO; {ipo.symbol} is {ipo.status}.", code="invalid_ipo_status"
            )
        if final_issue_price is not None:
            if not (ipo.price_band_low <= final_issue_price <= ipo.price_band_high):
                raise DomainError("Final issue price must be within the price band.", code="invalid_issue_price")
            ipo.final_issue_price = final_issue_price
        price = ipo.issue_price
        result = AllotmentResult(ipo_id=ipo.id, issue_price=price, seed=seed)

        to_update = []
        for category in InvestorCategory:
            # Deterministic order so a given seed always reproduces the same lottery.
            bids = list(
                Subscription.objects.filter(ipo=ipo, category=category, status=Subscription.Status.PENDING)
                .order_by("id")
                .only("id", "lots", "shares_applied", "bid_price", "amount")
            )
            valid = [b for b in bids if b.bid_price >= price]
            rejected = [b for b in bids if b.bid_price < price]

            reserved = ipo.reserved_shares(category)
            lots = distribute_lots(
                [b.lots for b in valid],
                reserved // ipo.lot_size,
                rng,
                min_lot_lottery=category in MIN_LOT_CATEGORIES,
            )

            allotted_total = 0
            winners = 0
            for bid, lot_count in zip(valid, lots):
                bid.shares_allotted = lot_count * ipo.lot_size
                bid.status = Subscription.Status.ALLOTTED if lot_count else Subscription.Status.NOT_ALLOTTED
                bid.refund_amount = bid.amount - price * bid.shares_allotted
                allotted_total += bid.shares_allotted
                winners += bool(lot_count)
            for bid in rejected:
                bid.shares_allotted = 0
                bid.status = Subscription.Status.NOT_ALLOTTED
                bid.refund_amount = bid.amount
            to_update.extend(bids)

            result.categories.append(
                CategoryResult(
                    category=category.value,
                    shares_reserved=reserved,
                    shares_bid=sum(b.shares_applied for b in bids),
                    shares_allotted=allotted_total,
                    applications=len(bids),
                    successful_applications=winners,
                    rejected_below_issue_price=len(rejected),
                )
            )

        now = timezone.now()
        for bid in to_update:
            bid.updated_at = now
        Subscription.objects.bulk_update(
            to_update, ["shares_allotted", "status", "refund_amount", "updated_at"], batch_size=2000
        )

        ipo.status = IPO.Status.ALLOTTED
        ipo.allotment_date = timezone.localdate()
        ipo.save(update_fields=["status", "allotment_date", "final_issue_price", "updated_at"])

    logger.info(
        "Allotment complete for IPO %s: %s shares to %s bids (seed=%s)",
        ipo.symbol,
        result.total_shares_allotted,
        len(to_update),
        seed,
    )
    return result
