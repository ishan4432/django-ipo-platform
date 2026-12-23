"""Generate realistic sample data: IPOs in every lifecycle stage, investors and 50K+ bids."""

import math
import random
import string
import time
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from ipo.models import IPO, RETAIL_MAX_APPLICATION, Investor, InvestorCategory, Subscription
from ipo.services.allotment import process_allotment

SECTORS = [
    "Banking", "Fintech", "IT Services", "Pharmaceuticals", "Renewable Energy", "Automobile",
    "FMCG", "Infrastructure", "Logistics", "Real Estate", "Chemicals", "Healthcare", "Retail", "Telecom",
]
NAME_PARTS_A = ["Shree", "Bharat", "Nova", "Apex", "Vertex", "Indus", "Sagar", "Zenith", "Prime", "Ganga", "Aarav", "Lotus"]
NAME_PARTS_B = ["Tech", "Finance", "Pharma", "Energy", "Motors", "Foods", "Infra", "Logistics", "Realty", "Chem", "Health", "Retail"]
FIRST_NAMES = ["Aarav", "Vivaan", "Aditya", "Ananya", "Diya", "Ishaan", "Kavya", "Rohan", "Saanvi", "Arjun", "Meera", "Kabir"]
LAST_NAMES = ["Sharma", "Iyer", "Reddy", "Patel", "Gupta", "Nair", "Singh", "Rao", "Mehta", "Das", "Joshi", "Kulkarni"]

# Target share of investors per category.
CATEGORY_WEIGHTS = [(InvestorCategory.RETAIL, 0.85), (InvestorCategory.HNI, 0.12), (InvestorCategory.QIB, 0.03)]


def make_pan(i: int) -> str:
    letters = string.ascii_uppercase
    head = ""
    n = i
    for _ in range(5):
        head += letters[n % 26]
        n //= 26
    return f"{head}{i % 10000:04d}{letters[(i * 7) % 26]}"


class Command(BaseCommand):
    help = "Seed the database with sample IPOs, investors and subscriptions."

    def add_arguments(self, parser):
        parser.add_argument("--ipos", type=int, default=40)
        parser.add_argument("--investors", type=int, default=20000)
        parser.add_argument("--subscriptions", type=int, default=50000)
        parser.add_argument("--seed", type=int, default=42)
        parser.add_argument("--clear", action="store_true", help="Delete existing IPO data first.")

    def handle(self, *args, **opts):
        rng = random.Random(opts["seed"])
        started = time.perf_counter()

        if opts["clear"]:
            Subscription.objects.all().delete()
            IPO.objects.all().delete()
            Investor.objects.filter(user__isnull=True).delete()
            self.stdout.write("Cleared existing data.")

        with transaction.atomic():
            ipos, finalize = self._create_ipos(opts["ipos"], rng)
            investors = self._create_investors(opts["investors"], rng)
            count = self._create_subscriptions(ipos, investors, opts["subscriptions"], rng)

        # Allot IPOs that should already be past allotment, then mark some as listed.
        for ipo, target in finalize:
            process_allotment(ipo.id, seed=rng.randrange(2**32))
            if target == IPO.Status.LISTED:
                ipo.refresh_from_db()
                ipo.status = IPO.Status.LISTED
                ipo.listing_price = (ipo.issue_price * Decimal(str(rng.uniform(0.85, 1.6)))).quantize(Decimal("0.01"))
                ipo.save(update_fields=["status", "listing_price", "updated_at"])

        total = IPO.objects.count() + Investor.objects.count() + Subscription.objects.count()
        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded {len(ipos)} IPOs, {len(investors)} investors, {count} subscriptions "
                f"({total} total records) in {time.perf_counter() - started:.1f}s."
            )
        )

    def _create_ipos(self, n, rng):
        today = timezone.localdate()
        used = set(IPO.objects.values_list("symbol", flat=True))
        objs, plan = [], []
        for i in range(n):
            # Lifecycle mix: 35% listed, 15% allotted, 15% closed, 15% open, 20% upcoming.
            roll = rng.random()
            if roll < 0.35:
                target, open_offset = IPO.Status.LISTED, -rng.randint(20, 400)
            elif roll < 0.50:
                target, open_offset = IPO.Status.ALLOTTED, -rng.randint(6, 9)
            elif roll < 0.65:
                target, open_offset = IPO.Status.CLOSED, -rng.randint(4, 5)
            elif roll < 0.80:
                target, open_offset = IPO.Status.OPEN, -rng.randint(0, 2)
            else:
                target, open_offset = IPO.Status.UPCOMING, rng.randint(1, 30)

            open_date = today + timedelta(days=open_offset)
            close_date = open_date + timedelta(days=2)
            low = Decimal(rng.randrange(50, 1500))
            high = (low * Decimal("1.05")).quantize(Decimal("1"))
            lot = max(1, math.ceil(14000 / float(high)))
            name = f"{rng.choice(NAME_PARTS_A)} {rng.choice(NAME_PARTS_B)} Ltd"
            base = "".join(w[:4] for w in name.upper().split()[:2])
            symbol, k = base, 1
            while symbol in used:
                k += 1
                symbol = f"{base}{k}"
            used.add(symbol)

            objs.append(
                IPO(
                    company_name=name,
                    symbol=symbol,
                    sector=rng.choice(SECTORS),
                    exchange=rng.choice(IPO.Exchange.values),
                    issue_type=IPO.IssueType.MAINBOARD,
                    price_band_low=low,
                    price_band_high=high,
                    lot_size=lot,
                    total_shares=rng.randrange(20, 200) * 100_000,
                    open_date=open_date,
                    close_date=close_date,
                    listing_date=close_date + timedelta(days=5) if target != IPO.Status.UPCOMING else None,
                    # Anything past bidding starts as CLOSED; allotment moves it forward.
                    status=target if target in (IPO.Status.OPEN, IPO.Status.UPCOMING) else IPO.Status.CLOSED,
                )
            )
            plan.append(target)
        ipos = IPO.objects.bulk_create(objs)
        finalize = [(ipo, t) for ipo, t in zip(ipos, plan) if t in (IPO.Status.ALLOTTED, IPO.Status.LISTED)]
        return ipos, finalize

    def _create_investors(self, n, rng):
        start = Investor.objects.count() + 1
        cats, weights = zip(*CATEGORY_WEIGHTS)
        objs = []
        for i in range(start, start + n):
            first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
            objs.append(
                Investor(
                    name=f"{first} {last}",
                    pan=make_pan(i),
                    email=f"{first.lower()}.{last.lower()}{i}@example.com",
                    category=rng.choices(cats, weights)[0],
                )
            )
        return Investor.objects.bulk_create(objs, batch_size=5000)

    def _create_subscriptions(self, ipos, investors, n, rng):
        eligible = [ipo for ipo in ipos if ipo.status != IPO.Status.UPCOMING]
        if not eligible or not investors:
            return 0
        # Uneven demand: some IPOs are hot, others barely subscribed.
        weights = [rng.paretovariate(1.2) for _ in eligible]
        scale = n / sum(weights)
        cap = len(investors)  # one bid per investor per IPO
        counts = [min(cap, max(1, int(w * scale))) for w in weights]
        # Hand any shortfall (from rounding or capped IPOs) to IPOs with room left.
        shortfall = min(n, cap * len(eligible)) - sum(counts)
        while shortfall > 0:
            for i in range(len(counts)):
                if shortfall == 0:
                    break
                add = min(cap - counts[i], shortfall, max(1, shortfall // len(counts)))
                counts[i] += add
                shortfall -= add

        batch = []
        created = 0
        for ipo, k in zip(eligible, counts):
            for investor in rng.sample(investors, k):
                cat = investor.category
                # Most bid at the cut-off; a few bid lower in the band.
                bid = ipo.price_band_high if rng.random() < 0.9 else ipo.price_band_low
                price_unit = bid * ipo.lot_size
                retail_max = max(1, int(RETAIL_MAX_APPLICATION // price_unit))
                hni_min = retail_max + 1
                if cat == InvestorCategory.RETAIL:
                    lots = rng.choices([1, rng.randint(1, retail_max), retail_max], [0.5, 0.3, 0.2])[0]
                elif cat == InvestorCategory.HNI:
                    lots = rng.randint(hni_min, hni_min * 8)
                else:
                    lots = rng.randint(hni_min * 10, hni_min * 200)
                lots = min(lots, ipo.reserved_shares(cat) // ipo.lot_size) or 1
                shares = lots * ipo.lot_size
                batch.append(
                    Subscription(
                        ipo=ipo,
                        investor=investor,
                        category=cat,
                        lots=lots,
                        shares_applied=shares,
                        bid_price=bid,
                        amount=bid * shares,
                    )
                )
                if len(batch) >= 5000:
                    Subscription.objects.bulk_create(batch)
                    created += len(batch)
                    batch.clear()
        if batch:
            Subscription.objects.bulk_create(batch)
            created += len(batch)
        return created
