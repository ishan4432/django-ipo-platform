"""Measure P50/P95 latency and query counts for the main read paths.

Compares naive ORM access (N+1 queries) with the optimized querysets the API uses,
then times the real HTTP endpoints end to end.
"""

import statistics
import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import connection, reset_queries
from django.db.models import Sum
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from rest_framework import serializers
from rest_framework.throttling import SimpleRateThrottle

from ipo.api.serializers import IPOSerializer, SubscriptionSerializer
from ipo.models import IPO, Subscription
from ipo.services.subscriptions import subscription_totals_annotation


class NaiveIPOSerializer(IPOSerializer):
    """Computes totals per row, the classic N+1 pattern."""

    application_count = serializers.SerializerMethodField()
    shares_bid = serializers.SerializerMethodField()

    def _active(self, obj):
        return obj.subscriptions.exclude(status=Subscription.Status.WITHDRAWN)

    def get_application_count(self, obj):
        return self._active(obj).count()

    def get_shares_bid(self, obj):
        return self._active(obj).aggregate(s=Sum("shares_applied"))["s"]


def percentile(samples, pct):
    ordered = sorted(samples)
    k = max(0, min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1))))
    return ordered[k]


class Command(BaseCommand):
    help = "Benchmark naive vs optimized query patterns and the HTTP API."

    def add_arguments(self, parser):
        parser.add_argument("--iterations", type=int, default=100)

    def time_it(self, fn, n):
        samples = []
        with CaptureQueriesContext(connection) as ctx:
            fn()
        queries = len(ctx.captured_queries)
        for _ in range(n):
            start = time.perf_counter()
            fn()
            samples.append((time.perf_counter() - start) * 1000)
            reset_queries()
        return queries, statistics.median(samples), percentile(samples, 95)

    def report(self, label, queries, p50, p95):
        self.stdout.write(f"  {label:<38} {queries:>5} queries   p50 {p50:7.2f} ms   p95 {p95:7.2f} ms")

    def handle(self, *args, **opts):
        n = opts["iterations"]
        if not Subscription.objects.exists():
            self.stderr.write("No data found. Run `python manage.py seed_data` first.")
            return

        self.stdout.write(self.style.MIGRATE_HEADING(f"ORM + serialization ({n} iterations each)"))
        cases = {
            "IPO list, naive (per-row aggregates)": lambda: NaiveIPOSerializer(IPO.objects.all()[:20], many=True).data,
            "IPO list, optimized (annotate)": lambda: IPOSerializer(
                IPO.objects.annotate(**subscription_totals_annotation())[:20], many=True
            ).data,
            "Subscription list, naive (lazy FKs)": lambda: SubscriptionSerializer(
                Subscription.objects.order_by("-id")[:50], many=True
            ).data,
            "Subscription list, optimized": lambda: SubscriptionSerializer(
                Subscription.objects.select_related("ipo", "investor").order_by("-id")[:50], many=True
            ).data,
        }
        results = {}
        for label, fn in cases.items():
            results[label] = self.time_it(fn, n)
            self.report(label, *results[label])

        pairs = [
            ("IPO list, naive (per-row aggregates)", "IPO list, optimized (annotate)"),
            ("Subscription list, naive (lazy FKs)", "Subscription list, optimized"),
        ]
        for naive, opt in pairs:
            cut = (1 - results[opt][2] / results[naive][2]) * 100
            self.stdout.write(f"  -> {opt.split(',')[0]}: P95 {cut:.0f}% lower, queries {results[naive][0]} -> {results[opt][0]}")

        self.stdout.write(self.style.MIGRATE_HEADING("\nHTTP endpoints (end to end)"))
        user, _ = get_user_model().objects.get_or_create(username="benchmark", defaults={"is_staff": True})
        user.is_staff = True
        user.save()
        client = Client()
        client.force_login(user)
        ipo = IPO.objects.filter(subscriptions__isnull=False).first()
        endpoints = [
            "/api/ipos/",
            "/api/ipos/?status=OPEN",
            f"/api/ipos/{ipo.id}/subscription-status/",
            "/api/subscriptions/",
            f"/api/subscriptions/?ipo={ipo.id}",
        ]
        with override_settings(ALLOWED_HOSTS=["testserver"]), mock.patch.object(
            SimpleRateThrottle, "allow_request", return_value=True
        ):
            for url in endpoints:

                def call(url=url):
                    resp = client.get(url, HTTP_ACCEPT="application/json")
                    assert resp.status_code == 200, (url, resp.status_code)

                self.report(url, *self.time_it(call, n))
