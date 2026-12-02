import logging
from django.contrib.auth import get_user_model
from django.db.models import Count
from django.utils import timezone
from django.utils.html import strip_tags
from notifications.models import Notification, PushToken
from notifications.fcm import send_push_notification
from .models import Announcement

logger = logging.getLogger(__name__)
User = get_user_model()

AUDIENCE_TO_USER_TYPE = {
    Announcement.AUDIENCE_PLAYERS: 'player',
    Announcement.AUDIENCE_AGENTS: 'agent',
    Announcement.AUDIENCE_STAFF: 'staff',
}


def get_audience_users(audience):
    qs = User.objects.filter(is_active=True)
    user_type = AUDIENCE_TO_USER_TYPE.get(audience)
    if user_type:
        qs = qs.filter(user_type=user_type)
    return qs


def get_audience_size_map():
    rows = (
        User.objects.filter(is_active=True)
        .values('user_type')
        .annotate(total=Count('id'))
    )
    by_type = {row['user_type']: row['total'] for row in rows}
    total_active = sum(by_type.values())
    return {
        Announcement.AUDIENCE_ALL: total_active,
        Announcement.AUDIENCE_PLAYERS: by_type.get('player', 0),
        Announcement.AUDIENCE_AGENTS: by_type.get('agent', 0),
        Announcement.AUDIENCE_STAFF: by_type.get('staff', 0),
    }


def notify_announcement_audience(announcement):
    """
    Send in-app + push notifications to the announcement's active audience once
    the announcement is live and notify_on_publish is enabled. Idempotent via
    atomic conditional update of notified_at.
    """
    now = timezone.now()
    if not announcement.notify_on_publish or announcement.notified_at is not None:
        return 0
    if announcement.computed_status(now=now) != 'live':
        return 0

    claimed = Announcement.objects.filter(
        pk=announcement.pk,
        notified_at__isnull=True,
    ).update(notified_at=now)
    if not claimed:
        return 0

    announcement.notified_at = now

    title = (announcement.title or 'New announcement')[:255]
    raw_summary = (announcement.summary or '').strip()
    if raw_summary:
        body = raw_summary
    else:
        plain = ' '.join(strip_tags(announcement.content or '').split())
        body = plain[:120] if plain else title
    link = f'/announcements/{announcement.id}'

    recipient_ids = list(
        get_audience_users(announcement.audience).values_list('id', flat=True)
    )
    if not recipient_ids:
        return 0

    notifications = [
        Notification(user_id=uid, title=title, body=body, link=link)
        for uid in recipient_ids
    ]
    Notification.objects.bulk_create(notifications, batch_size=500)

    tokens = list(
        PushToken.objects.filter(
            user_id__in=recipient_ids,
            is_active=True,
        ).values_list('fcm_token', flat=True)
    )
    if tokens:
        chunk_size = 400
        for idx in range(0, len(tokens), chunk_size):
            chunk = tokens[idx:idx + chunk_size]
            try:
                send_push_notification(chunk, title, body, link)
            except Exception as exc:
                logger.warning('Announcement push batch failed for #%s: %s', announcement.id, exc)

    return len(recipient_ids)
