"""Domain models: IPOs, investors, subscriptions (bids) and allotment results."""

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class InvestorCategory(models.TextChoices):
    RETAIL = "RETAIL", "Retail Individual Investor"
    HNI = "HNI", "Non-Institutional Investor"
    QIB = "QIB", "Qualified Institutional Buyer"


# Max application amount for a retail investor, per SEBI rules.
RETAIL_MAX_APPLICATION = Decimal("200000")


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class IPO(TimestampedModel):
    class Status(models.TextChoices):
        UPCOMING = "UPCOMING", "Upcoming"
        OPEN = "OPEN", "Open"
        CLOSED = "CLOSED", "Closed"
        ALLOTTED = "ALLOTTED", "Allotted"
        LISTED = "LISTED", "Listed"

    class Exchange(models.TextChoices):
        NSE = "NSE", "NSE"
        BSE = "BSE", "BSE"
        BOTH = "BOTH", "NSE & BSE"

    class IssueType(models.TextChoices):
        MAINBOARD = "MAINBOARD", "Mainboard"
        SME = "SME", "SME"

    company_name = models.CharField(max_length=200)
    symbol = models.CharField(
        max_length=20,
        unique=True,
        validators=[RegexValidator(r"^[A-Z0-9&-]+$", "Symbol must be uppercase letters, digits, & or -.")],
    )
    sector = models.CharField(max_length=100)
    exchange = models.CharField(max_length=4, choices=Exchange.choices, default=Exchange.BOTH)
    issue_type = models.CharField(max_length=10, choices=IssueType.choices, default=IssueType.MAINBOARD)

    price_band_low = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(1)])
    price_band_high = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(1)])
    lot_size = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    total_shares = models.PositiveBigIntegerField(validators=[MinValueValidator(1)])

    # Share of the issue reserved for each investor category, in percent.
    retail_quota_pct = models.PositiveSmallIntegerField(default=35)
    hni_quota_pct = models.PositiveSmallIntegerField(default=15)
    qib_quota_pct = models.PositiveSmallIntegerField(default=50)

    open_date = models.DateField()
    close_date = models.DateField()
    allotment_date = models.DateField(null=True, blank=True)
    listing_date = models.DateField(null=True, blank=True)

    status = models.CharField(max_length=10, choices=Status.choices, default=Status.UPCOMING)
    final_issue_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    listing_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)

    class Meta:
        ordering = ["-open_date", "id"]
        indexes = [
            # Main listing query: filter by status, newest first.
            models.Index(fields=["status", "-open_date"], name="ipo_status_open_idx"),
            models.Index(fields=["open_date", "close_date"], name="ipo_window_idx"),
            models.Index(fields=["sector"], name="ipo_sector_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(price_band_high__gte=F("price_band_low")), name="ipo_price_band_valid"
            ),
            models.CheckConstraint(condition=Q(close_date__gte=F("open_date")), name="ipo_dates_valid"),
            models.CheckConstraint(
                condition=Q(retail_quota_pct=100 - F("hni_quota_pct") - F("qib_quota_pct")),
                name="ipo_quota_sums_to_100",
            ),
        ]

    def __str__(self):
        return f"{self.company_name} ({self.symbol})"

    @property
    def issue_price(self) -> Decimal:
        """Price used for allotment: final price if fixed, else the cap of the band."""
        return self.final_issue_price or self.price_band_high

    def quota_pct(self, category: str) -> int:
        return {
            InvestorCategory.RETAIL: self.retail_quota_pct,
            InvestorCategory.HNI: self.hni_quota_pct,
            InvestorCategory.QIB: self.qib_quota_pct,
        }[category]

    def reserved_shares(self, category: str) -> int:
        """Shares reserved for a category, rounded down to whole lots."""
        raw = self.total_shares * self.quota_pct(category) // 100
        return (raw // self.lot_size) * self.lot_size

    def is_accepting_bids(self, on_date=None) -> bool:
        today = on_date or timezone.localdate()
        return self.status == self.Status.OPEN and self.open_date <= today <= self.close_date


class Investor(TimestampedModel):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="investor"
    )
    name = models.CharField(max_length=150)
    pan = models.CharField(
        "PAN",
        max_length=10,
        unique=True,
        validators=[RegexValidator(r"^[A-Z]{5}[0-9]{4}[A-Z]$", "Enter a valid PAN, e.g. ABCDE1234F.")],
    )
    email = models.EmailField()
    category = models.CharField(max_length=6, choices=InvestorCategory.choices, default=InvestorCategory.RETAIL)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.name} ({self.pan})"


class Subscription(TimestampedModel):
    """A single bid placed by an investor in an IPO."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending allotment"
        ALLOTTED = "ALLOTTED", "Allotted"
        NOT_ALLOTTED = "NOT_ALLOTTED", "Not allotted"
        WITHDRAWN = "WITHDRAWN", "Withdrawn"

    ipo = models.ForeignKey(IPO, on_delete=models.PROTECT, related_name="subscriptions")
    investor = models.ForeignKey(Investor, on_delete=models.PROTECT, related_name="subscriptions")
    # Copied from the investor at bid time so allotment never needs a join.
    category = models.CharField(max_length=6, choices=InvestorCategory.choices)
    lots = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    # lots * lot_size, stored so aggregation and allotment don't join the IPO table.
    shares_applied = models.PositiveBigIntegerField()
    bid_price = models.DecimalField(max_digits=10, decimal_places=2)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    shares_allotted = models.PositiveBigIntegerField(default=0)
    refund_amount = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0"))

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            # Allotment and subscription-status aggregation scan by (ipo, category, status).
            models.Index(fields=["ipo", "category", "status"], name="sub_ipo_cat_status_idx"),
            # "My applications" view for an investor, newest first.
            models.Index(fields=["investor", "-created_at"], name="sub_investor_recent_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["ipo", "investor"],
                condition=~Q(status="WITHDRAWN"),
                name="one_active_bid_per_investor_per_ipo",
            ),
        ]

    def __str__(self):
        return f"{self.investor_id} -> {self.ipo_id}: {self.lots} lots"
