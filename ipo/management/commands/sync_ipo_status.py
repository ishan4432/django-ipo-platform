"""Move IPOs between UPCOMING, OPEN and CLOSED based on today's date. Run daily via cron."""

from django.core.management.base import BaseCommand
from django.utils import timezone

from ipo.models import IPO


class Command(BaseCommand):
    help = "Open and close IPO bidding windows based on their dates."

    def handle(self, *args, **opts):
        today = timezone.localdate()
        opened = IPO.objects.filter(
            status=IPO.Status.UPCOMING, open_date__lte=today, close_date__gte=today
        ).update(status=IPO.Status.OPEN, updated_at=timezone.now())
        closed = IPO.objects.filter(
            status__in=[IPO.Status.UPCOMING, IPO.Status.OPEN], close_date__lt=today
        ).update(status=IPO.Status.CLOSED, updated_at=timezone.now())
        self.stdout.write(self.style.SUCCESS(f"Opened {opened} IPO(s), closed {closed} IPO(s)."))
