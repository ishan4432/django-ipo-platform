import django_filters

from ipo.models import IPO, Subscription


class IPOFilter(django_filters.FilterSet):
    open_from = django_filters.DateFilter(field_name="open_date", lookup_expr="gte")
    open_to = django_filters.DateFilter(field_name="open_date", lookup_expr="lte")
    sector = django_filters.CharFilter(lookup_expr="iexact")

    class Meta:
        model = IPO
        fields = ["status", "exchange", "issue_type", "sector"]


class SubscriptionFilter(django_filters.FilterSet):
    class Meta:
        model = Subscription
        fields = ["ipo", "investor", "status", "category"]
