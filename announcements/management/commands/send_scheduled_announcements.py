from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone
from announcements.models import Announcement
from announcements.services import notify_announcement_audience


class Command(BaseCommand):
    help = 'Send notifications for scheduled announcements that have gone live.'

    def handle(self, *args, **options):
        now = timezone.now()
        due = (
            Announcement.objects.filter(
                is_published=True,
                notify_on_publish=True,
                notified_at__isnull=True,
            )
            .filter(Q(published_at__isnull=True) | Q(published_at__lte=now))
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        )

        processed = 0
        notified_users = 0
        for announcement in due.iterator():
            sent = notify_announcement_audience(announcement)
            if sent > 0 or announcement.notified_at is not None:
                processed += 1
                notified_users += sent

        self.stdout.write(
            self.style.SUCCESS(
                f'Processed {processed} announcement(s), notified {notified_users} user(s).'
            )
        )
