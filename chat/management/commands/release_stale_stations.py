from django.core.management.base import BaseCommand

from chat.station_utils import release_stale_stations


class Command(BaseCommand):
    help = 'Release support stations whose staff heartbeat is stale.'

    def handle(self, *args, **options):
        released = release_stale_stations()
        self.stdout.write(
            self.style.SUCCESS(f'Released {len(released)} stale support station(s).')
        )
