from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from ipo.models import IPO, InvestorCategory, Subscription
from ipo.services import allotment
from ipo.services.exceptions import ConflictError, DomainError
from ipo.services.subscriptions import place_bid, subscription_status, withdraw_bid

from .factories import make_bid, make_investor, make_ipo


class PlaceBidTests(TestCase):
    def setUp(self):
        self.ipo = make_ipo()
        self.retail = make_investor()

    def test_valid_bid_computes_amount_and_category(self):
        sub = place_bid(ipo=self.ipo, investor=self.retail, lots=2, bid_price=Decimal("100"))
        self.assertEqual(sub.shares_applied, 200)
        self.assertEqual(sub.amount, Decimal("20000.00"))
        self.assertEqual(sub.category, InvestorCategory.RETAIL)

    def test_rejects_closed_ipo(self):
        self.ipo.status = IPO.Status.CLOSED
        self.ipo.save()
        with self.assertRaises(DomainError) as ctx:
            place_bid(ipo=self.ipo, investor=self.retail, lots=1, bid_price=Decimal("100"))
        self.assertEqual(ctx.exception.code, "ipo_not_open")

    def test_rejects_open_status_outside_date_window(self):
        self.ipo.close_date = timezone.localdate() - timedelta(days=1)
        self.ipo.open_date = self.ipo.close_date - timedelta(days=2)
        self.ipo.save()
        with self.assertRaises(DomainError):
            place_bid(ipo=self.ipo, investor=self.retail, lots=1, bid_price=Decimal("100"))

    def test_rejects_price_outside_band(self):
        with self.assertRaises(DomainError) as ctx:
            place_bid(ipo=self.ipo, investor=self.retail, lots=1, bid_price=Decimal("101"))
        self.assertEqual(ctx.exception.code, "bid_outside_price_band")

    def test_retail_limit(self):
        # 21 lots * ₹10,000 = ₹2.1 lakh > ₹2 lakh
        with self.assertRaises(DomainError) as ctx:
            place_bid(ipo=self.ipo, investor=self.retail, lots=21, bid_price=Decimal("100"))
        self.assertEqual(ctx.exception.code, "retail_limit_exceeded")

    def test_hni_minimum(self):
        hni = make_investor(InvestorCategory.HNI)
        with self.assertRaises(DomainError) as ctx:
            place_bid(ipo=self.ipo, investor=hni, lots=20, bid_price=Decimal("100"))
        self.assertEqual(ctx.exception.code, "hni_minimum_not_met")
        place_bid(ipo=self.ipo, investor=hni, lots=21, bid_price=Decimal("100"))

    def test_duplicate_bid_conflicts_but_rebid_after_withdraw_is_allowed(self):
        first = place_bid(ipo=self.ipo, investor=self.retail, lots=1, bid_price=Decimal("100"))
        with self.assertRaises(ConflictError):
            place_bid(ipo=self.ipo, investor=self.retail, lots=1, bid_price=Decimal("100"))
        withdraw_bid(first)
        self.assertEqual(first.refund_amount, first.amount)
        place_bid(ipo=self.ipo, investor=self.retail, lots=1, bid_price=Decimal("100"))

    def test_subscription_status_aggregates_by_category(self):
        for _ in range(3):
            make_bid(self.ipo, make_investor(), lots=2)
        make_bid(self.ipo, make_investor(), lots=5, status=Subscription.Status.WITHDRAWN)
        with self.assertNumQueries(1):
            status = subscription_status(self.ipo)
        retail = next(c for c in status["categories"] if c["category"] == "RETAIL")
        self.assertEqual(retail["applications"], 3)
        self.assertEqual(retail["shares_bid"], 600)
        self.assertEqual(retail["shares_reserved"], 35_000)


class ProcessAllotmentTests(TestCase):
    def setUp(self):
        # Retail reserve: 35,000 shares = 350 lots.
        self.ipo = make_ipo(status=IPO.Status.CLOSED)

    def test_requires_closed_ipo(self):
        self.ipo.status = IPO.Status.OPEN
        self.ipo.save()
        with self.assertRaises(DomainError):
            allotment.process_allotment(self.ipo.id, seed=1)

    def test_undersubscribed_category_is_allotted_in_full(self):
        bid = make_bid(self.ipo, make_investor(), lots=3)
        allotment.process_allotment(self.ipo.id, seed=1)
        bid.refresh_from_db()
        self.assertEqual(bid.status, Subscription.Status.ALLOTTED)
        self.assertEqual(bid.shares_allotted, 300)
        self.assertEqual(bid.refund_amount, Decimal("0"))
        self.ipo.refresh_from_db()
        self.assertEqual(self.ipo.status, IPO.Status.ALLOTTED)
        self.assertIsNotNone(self.ipo.allotment_date)

    def test_oversubscribed_retail_uses_lottery(self):
        bids = [make_bid(self.ipo, make_investor(), lots=2) for _ in range(500)]
        result = allotment.process_allotment(self.ipo.id, seed=99)
        retail = next(c for c in result.categories if c.category == "RETAIL")
        self.assertEqual(retail.successful_applications, 350)
        self.assertEqual(retail.shares_allotted, 35_000)
        statuses = Subscription.objects.filter(id__in=[b.id for b in bids]).values_list("status", "shares_allotted")
        self.assertTrue(all(s in {("ALLOTTED", 100), ("NOT_ALLOTTED", 0)} for s in statuses))
        losers = Subscription.objects.filter(status="NOT_ALLOTTED")
        self.assertTrue(all(b.refund_amount == b.amount for b in losers))

    def test_bids_below_final_price_are_refunded(self):
        low = make_bid(self.ipo, make_investor(), lots=1, bid_price=Decimal("96"))
        ok = make_bid(self.ipo, make_investor(), lots=1, bid_price=Decimal("100"))
        allotment.process_allotment(self.ipo.id, seed=1, final_issue_price=Decimal("98"))
        low.refresh_from_db()
        ok.refresh_from_db()
        self.assertEqual(low.status, Subscription.Status.NOT_ALLOTTED)
        self.assertEqual(low.refund_amount, low.amount)
        # Bid at ₹100, allotted at ₹98: refund the ₹2/share difference.
        self.assertEqual(ok.refund_amount, Decimal("200.00"))

    def test_cannot_allot_twice(self):
        make_bid(self.ipo, make_investor(), lots=1)
        allotment.process_allotment(self.ipo.id, seed=1)
        with self.assertRaises(DomainError):
            allotment.process_allotment(self.ipo.id, seed=1)
