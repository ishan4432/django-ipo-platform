from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APITestCase
from rest_framework.throttling import SimpleRateThrottle

from ipo.models import IPO, InvestorCategory, Subscription

from .factories import make_bid, make_investor, make_ipo

User = get_user_model()


class BaseAPITest(APITestCase):
    def setUp(self):
        patcher = mock.patch.object(SimpleRateThrottle, "allow_request", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.staff = User.objects.create_user("staff", password="pw", is_staff=True)
        self.alice = User.objects.create_user("alice", password="pw")
        self.bob = User.objects.create_user("bob", password="pw")

    def query_count(self, url):
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200, resp.content)
        return len(ctx.captured_queries)


class EnvelopeAndPaginationTests(BaseAPITest):
    def test_list_is_enveloped_with_pagination_meta(self):
        for _ in range(3):
            make_ipo()
        resp = self.client.get("/api/ipos/?page_size=2")
        body = resp.json()
        self.assertTrue(body["success"])
        self.assertEqual(len(body["data"]), 2)
        page = body["meta"]["pagination"]
        self.assertEqual((page["page"], page["total_items"], page["total_pages"]), (1, 3, 2))
        self.assertIsNotNone(page["next"])

    def test_detail_is_enveloped(self):
        ipo = make_ipo()
        body = self.client.get(f"/api/ipos/{ipo.id}/").json()
        self.assertEqual(body["data"]["symbol"], ipo.symbol)
        self.assertEqual(body["data"]["min_investment"], "10000.00")

    def test_not_found_error_shape(self):
        body = self.client.get("/api/ipos/999999/").json()
        self.assertEqual(body, {"success": False, "error": {"code": "not_found", "message": mock.ANY, "details": {}}})

    def test_health(self):
        self.assertEqual(self.client.get("/api/health/").json()["data"]["status"], "ok")


class IPOAPITests(BaseAPITest):
    payload = {
        "company_name": "Bluechip Payments Ltd",
        "symbol": "bluepay",
        "sector": "Fintech",
        "price_band_low": "200",
        "price_band_high": "210",
        "lot_size": 70,
        "total_shares": 1_000_000,
        "open_date": "2026-11-02",
        "close_date": "2026-11-04",
    }

    def test_anonymous_cannot_create(self):
        self.assertIn(self.client.post("/api/ipos/", self.payload).status_code, (401, 403))

    def test_staff_create_normalises_symbol(self):
        self.client.force_authenticate(self.staff)
        resp = self.client.post("/api/ipos/", self.payload)
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.json()["data"]["symbol"], "BLUEPAY")
        self.assertEqual(resp.json()["data"]["status"], "UPCOMING")

    def test_validation_errors_are_field_keyed(self):
        self.client.force_authenticate(self.staff)
        bad = {**self.payload, "price_band_high": "150", "close_date": "2026-11-01", "qib_quota_pct": 60}
        body = self.client.post("/api/ipos/", bad).json()
        self.assertEqual(body["error"]["code"], "validation_error")
        self.assertEqual(set(body["error"]["details"]), {"price_band_high", "close_date", "non_field_errors"})

    def test_partial_update_validates_against_existing_values(self):
        ipo = make_ipo()
        self.client.force_authenticate(self.staff)
        resp = self.client.patch(f"/api/ipos/{ipo.id}/", {"price_band_high": "50"})
        self.assertEqual(resp.status_code, 400)

    def test_filter_and_search(self):
        make_ipo(company_name="Alpha Pharma", status=IPO.Status.UPCOMING)
        make_ipo(company_name="Beta Pharma")
        data = self.client.get("/api/ipos/?status=OPEN&search=pharma").json()["data"]
        self.assertEqual([d["company_name"] for d in data], ["Beta Pharma"])

    def test_list_includes_totals_with_constant_queries(self):
        ipo = make_ipo()
        make_bid(ipo, make_investor(), lots=2)
        make_bid(ipo, make_investor(), lots=3, status=Subscription.Status.WITHDRAWN)
        row = self.client.get("/api/ipos/").json()["data"][0]
        self.assertEqual((row["application_count"], row["shares_bid"]), (1, 200))

        few = self.query_count("/api/ipos/")
        for _ in range(10):
            make_bid(make_ipo(), make_investor())
        self.assertEqual(self.query_count("/api/ipos/"), few)  # COUNT + page, no per-row queries

    def test_subscription_status_endpoint(self):
        ipo = make_ipo()
        make_bid(ipo, make_investor(), lots=4)
        data = self.client.get(f"/api/ipos/{ipo.id}/subscription-status/").json()["data"]
        retail = next(c for c in data["categories"] if c["category"] == "RETAIL")
        self.assertEqual(retail["shares_bid"], 400)


class SubscriptionAPITests(BaseAPITest):
    def setUp(self):
        super().setUp()
        self.ipo = make_ipo()
        self.alice_inv = make_investor(user=self.alice)
        self.bob_inv = make_investor(user=self.bob)

    def test_requires_authentication(self):
        self.assertIn(self.client.get("/api/subscriptions/").status_code, (401, 403))

    def test_user_bids_as_own_profile_even_if_another_investor_is_passed(self):
        self.client.force_authenticate(self.alice)
        resp = self.client.post(
            "/api/subscriptions/", {"ipo": self.ipo.id, "investor": self.bob_inv.id, "lots": 2, "bid_price": "100"}
        )
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.json()["data"]["investor"]["id"], self.alice_inv.id)

    def test_business_rule_error_shape(self):
        self.client.force_authenticate(self.alice)
        body = self.client.post("/api/subscriptions/", {"ipo": self.ipo.id, "lots": 1, "bid_price": "120"}).json()
        self.assertEqual(body["error"]["code"], "bid_outside_price_band")
        self.assertIn("bid_price", body["error"]["details"])

    def test_duplicate_bid_returns_409(self):
        self.client.force_authenticate(self.alice)
        data = {"ipo": self.ipo.id, "lots": 1, "bid_price": "100"}
        self.assertEqual(self.client.post("/api/subscriptions/", data).status_code, 201)
        resp = self.client.post("/api/subscriptions/", data)
        self.assertEqual((resp.status_code, resp.json()["error"]["code"]), (409, "duplicate_bid"))

    def test_users_only_see_their_own_bids(self):
        make_bid(self.ipo, self.alice_inv)
        make_bid(self.ipo, self.bob_inv)
        self.client.force_authenticate(self.alice)
        data = self.client.get("/api/subscriptions/").json()["data"]
        self.assertEqual([d["investor"]["id"] for d in data], [self.alice_inv.id])
        other = Subscription.objects.get(investor=self.bob_inv)
        self.assertEqual(self.client.get(f"/api/subscriptions/{other.id}/").status_code, 404)

    def test_withdraw(self):
        sub = make_bid(self.ipo, self.alice_inv)
        self.client.force_authenticate(self.alice)
        data = self.client.post(f"/api/subscriptions/{sub.id}/withdraw/").json()["data"]
        self.assertEqual(data["status"], "WITHDRAWN")

    def test_cursor_pagination_and_constant_queries(self):
        self.client.force_authenticate(self.staff)
        for _ in range(3):
            make_bid(self.ipo, make_investor())
        few = self.query_count("/api/subscriptions/")
        other_ipo = make_ipo()
        for _ in range(30):
            make_bid(other_ipo, make_investor())
        self.assertEqual(self.query_count("/api/subscriptions/"), few)  # select_related: no N+1

        body = self.client.get("/api/subscriptions/?page_size=10").json()
        self.assertEqual(len(body["data"]), 10)
        self.assertIn("cursor=", body["meta"]["pagination"]["next"])


class AllotmentAPITests(BaseAPITest):
    def test_staff_allots_and_public_checks_by_pan(self):
        ipo = make_ipo(status=IPO.Status.CLOSED)
        inv = make_investor(InvestorCategory.RETAIL)
        make_bid(ipo, inv, lots=2)

        self.client.force_authenticate(self.alice)
        self.assertEqual(self.client.post(f"/api/ipos/{ipo.id}/allot/").status_code, 403)

        self.client.force_authenticate(self.staff)
        resp = self.client.post(f"/api/ipos/{ipo.id}/allot/", {"seed": 5})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()["data"]["total_shares_allotted"], 200)

        self.client.force_authenticate(None)
        data = self.client.get(f"/api/ipos/{ipo.id}/allotment-status/?pan={inv.pan.lower()}").json()["data"]
        self.assertEqual(data[0]["status"], "ALLOTTED")
        self.assertEqual(data[0]["shares_allotted"], 200)

    def test_allotment_status_before_allotment(self):
        ipo = make_ipo(status=IPO.Status.CLOSED)
        body = self.client.get(f"/api/ipos/{ipo.id}/allotment-status/?pan=ABCDE1234F").json()
        self.assertEqual(body["error"]["code"], "allotment_pending")


class InvestorAPITests(BaseAPITest):
    def test_me_create_and_fetch(self):
        self.client.force_authenticate(self.alice)
        resp = self.client.post("/api/investors/me/", {"name": "Alice", "pan": "abcde1234f", "email": "a@x.com"})
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.json()["data"]["pan"], "ABCDE1234F")
        self.assertEqual(self.client.get("/api/investors/me/").json()["data"]["name"], "Alice")

    def test_invalid_pan(self):
        self.client.force_authenticate(self.alice)
        body = self.client.post("/api/investors/me/", {"name": "A", "pan": "1234", "email": "a@x.com"}).json()
        self.assertIn("pan", body["error"]["details"])

    def test_non_staff_cannot_list_others(self):
        make_investor()
        self.client.force_authenticate(self.alice)
        self.assertEqual(self.client.get("/api/investors/").json()["data"], [])


class RegistrationAPITests(APITestCase):

    def test_anonymous_user_can_register(self):
        payload = {
            "username": "newinvestor",
            "email": "investor@example.com",
            "password": "StrongPass!927",
        }

        response = self.client.post(
            "/api/auth/register/",
            payload,
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.content)

        user = User.objects.get(username="newinvestor")

        self.assertTrue(user.check_password("StrongPass!927"))
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertIn("Investor", user.groups.values_list("name", flat=True))

    def test_registration_does_not_allow_staff_privileges(self):
        payload = {
            "username": "normaluser",
            "email": "normal@example.com",
            "password": "StrongPass!927",
            "is_staff": True,
            "is_superuser": True,
        }

        response = self.client.post(
            "/api/auth/register/",
            payload,
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.content)

        user = User.objects.get(username="normaluser")

        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_weak_password_is_rejected(self):
        payload = {
            "username": "weakuser",
            "email": "weak@example.com",
            "password": "123",
        }

        response = self.client.post(
            "/api/auth/register/",
            payload,
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username="weakuser").exists())

    def test_duplicate_username_is_rejected(self):
        User.objects.create_user(
            username="existinguser",
            password="ExistingPass!927",
        )

        payload = {
            "username": "existinguser",
            "email": "new@example.com",
            "password": "StrongPass!927",
        }

        response = self.client.post(
            "/api/auth/register/",
            payload,
            format="json",
        )

        self.assertEqual(response.status_code, 400)

    def test_registration_assigns_investor_group(self):
        payload = {
            "username": "groupuser",
            "email": "group@example.com",
            "password": "StrongPass!927",
        }

        response = self.client.post(
            "/api/auth/register/",
            payload,
            format="json",
        )

        self.assertEqual(response.status_code, 201, response.content)

        user = User.objects.get(username="groupuser")
        investor_group = Group.objects.get(name="Investor")

        self.assertTrue(user.groups.filter(pk=investor_group.pk).exists())
