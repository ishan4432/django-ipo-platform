from django.contrib import admin

from .models import IPO, Investor, Subscription


@admin.register(IPO)
class IPOAdmin(admin.ModelAdmin):
    list_display = ["symbol", "company_name", "status", "exchange", "open_date", "close_date", "price_band_high"]
    list_filter = ["status", "exchange", "issue_type", "sector"]
    search_fields = ["symbol", "company_name"]
    date_hierarchy = "open_date"


@admin.register(Investor)
class InvestorAdmin(admin.ModelAdmin):
    list_display = ["name", "pan", "category", "email"]
    list_filter = ["category"]
    search_fields = ["name", "pan", "email"]
    raw_id_fields = ["user"]


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ["id", "ipo", "investor", "category", "lots", "bid_price", "status", "shares_allotted"]
    list_filter = ["status", "category"]
    search_fields = ["investor__pan", "ipo__symbol"]
    raw_id_fields = ["ipo", "investor"]
    list_select_related = ["ipo", "investor"]
