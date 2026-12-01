import logging

from .models import StaffAuditLog

logger = logging.getLogger(__name__)


def log_staff_action(
    request_or_user,
    action,
    target_type,
    target_id,
    target_label,
    detail='',
    **metadata,
):
    """
    Record an immutable staff audit log entry.
    Never raises so auditing can never break the primary action.
    """
    try:
        user = getattr(request_or_user, 'user', request_or_user)
        is_auth = bool(user and getattr(user, 'is_authenticated', False))
        actor = user if is_auth else None
        actor_username = (getattr(user, 'username', '') or '') if is_auth else 'System'

        return StaffAuditLog.objects.create(
            actor=actor,
            actor_username=actor_username[:150],
            action=str(action)[:40],
            target_type=str(target_type)[:40],
            target_id=str(target_id)[:64],
            target_label=str(target_label)[:255],
            detail=str(detail or '')[:255],
            metadata=metadata or {},
        )
    except Exception:
        logger.warning(
            'Failed to record staff audit log action=%s target=%s:%s',
            action,
            target_type,
            target_id,
            exc_info=True,
        )
        return None
