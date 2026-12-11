from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Count, OuterRef, Q, Subquery
from django.utils import timezone

from .models import Message, Room, SupportRoom


def get_station_stale_minutes():
    return int(getattr(settings, 'STATION_STALE_MINUTES', 10))


def get_station_inactive_minutes():
    return int(getattr(settings, 'STATION_INACTIVE_MINUTES', 3))


def is_station_inactive(station, now=None):
    if not station.staff_id:
        return False
    if not station.staff_last_seen:
        return False
    now = now or timezone.now()
    cutoff = now - timedelta(minutes=get_station_inactive_minutes())
    return station.staff_last_seen < cutoff


def release_stale_stations(now=None):
    """
    Lazily release occupied SupportRooms whose staff_last_seen is older than
    STATION_STALE_MINUTES. Occupied rooms with null staff_last_seen are initialized
    to `now` on first check so migration never releases active stations.
    """
    now = now or timezone.now()

    # Initialize legacy occupied rooms that have no staff_last_seen yet.
    SupportRoom.objects.filter(
        staff__isnull=False,
        staff_last_seen__isnull=True,
    ).update(staff_last_seen=now)

    cutoff = now - timedelta(minutes=get_station_stale_minutes())
    stale_ids = list(
        SupportRoom.objects.filter(
            staff__isnull=False,
            staff_last_seen__lt=cutoff,
        ).values_list('id', flat=True)
    )
    if not stale_ids:
        return []

    released = []
    with transaction.atomic():
        locked = (
            SupportRoom.objects.select_for_update()
            .filter(id__in=stale_ids, staff__isnull=False, staff_last_seen__lt=cutoff)
        )
        for station in locked:
            Room.objects.filter(
                current_handler=station.staff,
                status='OPEN',
                queue=station,
            ).update(current_handler=None)
            station.staff = None
            station.is_active = False
            station.staff_since = None
            station.staff_last_seen = None
            station.save(update_fields=['staff', 'is_active', 'staff_since', 'staff_last_seen'])
            released.append(station.id)
    return released


def adopt_unrouted_chats_for_station(station):
    """
    Adopt OPEN support chats in the same test scope that currently have no queue
    or an inactive queue, matching this station's room_type.
    Never touches chats already queued on another active station.
    """
    qs = Room.objects.filter(
        status='OPEN',
        room_type='support',
        is_test_room=station.is_test_room,
    ).filter(Q(queue__isnull=True) | Q(queue__is_active=False))

    if station.room_type == 'player':
        qs = qs.filter(client__user_type='player')
    elif station.room_type == 'agent':
        qs = qs.filter(client__user_type='agent')
    # 'event' or 'all' matches any client user_type

    return qs.update(queue=station)


def compute_station_stats_map(station_ids):
    """
    Compute open_chats, waiting_chats, unread, and oldest_waiting_at for all
    given station_ids in a single batch query (zero N+1).
    """
    stats = {
        sid: {
            'open_chats': 0,
            'waiting_chats': 0,
            'unread': 0,
            'oldest_waiting_at': None,
        }
        for sid in station_ids
    }
    if not station_ids:
        return stats

    latest_msg_qs = Message.objects.filter(
        room=OuterRef('pk'),
        is_deleted=False,
    ).order_by('-timestamp', '-id')

    rooms = (
        Room.objects.filter(
            status='OPEN',
            room_type='support',
            queue_id__in=station_ids,
        )
        .annotate(
            latest_sender_id=Subquery(latest_msg_qs.values('sender_id')[:1]),
            latest_msg_ts=Subquery(latest_msg_qs.values('timestamp')[:1]),
            unread_client_msgs=Count(
                'messages',
                filter=Q(messages__is_read=False, messages__is_deleted=False)
                & ~Q(messages__sender__user_type='staff'),
            ),
        )
        .values('queue_id', 'client_id', 'latest_sender_id', 'latest_msg_ts', 'unread_client_msgs')
    )

    for row in rooms:
        entry = stats.get(row['queue_id'])
        if not entry:
            continue
        entry['open_chats'] += 1
        entry['unread'] += row['unread_client_msgs'] or 0
        # Waiting means the client spoke last. A chat with no messages has
        # nothing to reply to (matches awaiting_reply in the staff room list).
        is_waiting = (
            row['client_id'] is not None
            and row['latest_sender_id'] == row['client_id']
        )
        if is_waiting:
            entry['waiting_chats'] += 1
            ts = row['latest_msg_ts']
            if ts is not None:
                if entry['oldest_waiting_at'] is None or ts < entry['oldest_waiting_at']:
                    entry['oldest_waiting_at'] = ts

    return stats


def attach_station_stats(stations):
    """Attach precomputed stats attributes onto a list of SupportRoom instances."""
    station_list = list(stations)
    stats_map = compute_station_stats_map([s.id for s in station_list])
    for station in station_list:
        s_stats = stats_map.get(station.id, {})
        station._open_chats = s_stats.get('open_chats', 0)
        station._waiting_chats = s_stats.get('waiting_chats', 0)
        station._unread = s_stats.get('unread', 0)
        station._oldest_waiting_at = s_stats.get('oldest_waiting_at')
    return station_list
