from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db.models import Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

from analytics.audit import log_staff_action
from analytics.models import StaffAuditLog
from points.models import PointsRedemptionRequest
from rewards.models import LoginStreakEntry, STREAK_TARGET_DAYS, StreakRedemptionRequest
from rewards.services import expire_stale_streak
from rewards.views import _build_user_avatar_url, _parse_int_param, _serialize_unified_request
from .models import StaffUserNote

User = get_user_model()


def _is_staff_user(user):
    return bool(user and user.is_authenticated and getattr(user, 'user_type', None) == 'staff')


def _get_user_normalized_requests(request, target_user, limit=5, offset=0):
    now = timezone.now()
    fetch_cap = offset + limit

    streak_qs = (
        StreakRedemptionRequest.objects.select_related('user', 'reviewed_by')
        .filter(user=target_user)
    )
    points_qs = (
        PointsRedemptionRequest.objects.select_related('user', 'reviewed_by')
        .filter(user=target_user)
    )

    total = streak_qs.count() + points_qs.count()
    streak_rows = list(streak_qs.order_by('-created_at', '-id')[:fetch_cap])
    points_rows = list(points_qs.order_by('-created_at', '-id')[:fetch_cap])

    merged = [('streak', r) for r in streak_rows] + [('points', r) for r in points_rows]
    merged.sort(key=lambda pair: (pair[1].created_at, pair[0], pair[1].id), reverse=True)
    page_slice = merged[offset : offset + limit]

    entries_by_user = {}
    if any(k == 'streak' and r.source == StreakRedemptionRequest.SOURCE_LOGIN_STREAK for k, r in page_slice):
        entries_by_user[target_user.id] = list(
            LoginStreakEntry.objects.filter(user=target_user).order_by('-login_date', '-created_at')
        )

    results = [
        _serialize_unified_request(request, kind, row, now, entries_by_user)
        for kind, row in page_slice
    ]
    next_offset = offset + limit if (offset + limit) < total else None
    return total, next_offset, results


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def staff_user_detail_view(request, user_id):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff users can view member workspaces.'}, status=status.HTTP_403_FORBIDDEN)

    target = get_object_or_404(User, pk=user_id)
    streak_obj = expire_stale_streak(target)

    # Latest Hi-Rollin username from redemption history
    latest_hr = (
        StreakRedemptionRequest.objects.filter(user=target)
        .exclude(hi_rollin_username='')
        .order_by('-created_at')
        .values_list('hi_rollin_username', flat=True)
        .first()
    )

    # Rewards summary
    streak_qs = StreakRedemptionRequest.objects.filter(user=target)
    points_qs = PointsRedemptionRequest.objects.filter(user=target)

    streak_paid = (
        streak_qs.filter(status=StreakRedemptionRequest.STATUS_COMPLETED).aggregate(s=Sum('amount'))['s']
        or Decimal('0.00')
    )
    points_paid = (
        points_qs.filter(status=PointsRedemptionRequest.STATUS_COMPLETED).aggregate(
            s=Sum('hi_rollin_credit_amount')
        )['s']
        or Decimal('0.00')
    )
    lifetime_paid = streak_paid + points_paid

    counts = {
        'paid': (
            streak_qs.filter(status=StreakRedemptionRequest.STATUS_COMPLETED).count()
            + points_qs.filter(status=PointsRedemptionRequest.STATUS_COMPLETED).count()
        ),
        'pending': (
            streak_qs.filter(status=StreakRedemptionRequest.STATUS_PENDING).count()
            + points_qs.filter(status=PointsRedemptionRequest.STATUS_PENDING).count()
        ),
        'approved': (
            streak_qs.filter(status=StreakRedemptionRequest.STATUS_APPROVED).count()
            + points_qs.filter(status=PointsRedemptionRequest.STATUS_APPROVED).count()
        ),
        'rejected': (
            streak_qs.filter(status=StreakRedemptionRequest.STATUS_REJECTED).count()
            + points_qs.filter(status=PointsRedemptionRequest.STATUS_REJECTED).count()
        ),
    }

    approved_statuses = [StreakRedemptionRequest.STATUS_APPROVED, StreakRedemptionRequest.STATUS_COMPLETED]
    review_pairs = list(
        streak_qs.filter(status__in=approved_statuses).values_list('created_at', 'reviewed_at')
    ) + list(
        points_qs.filter(status__in=approved_statuses).values_list('created_at', 'reviewed_at')
    )
    hours_list = [
        max(0.0, (rev - cre).total_seconds() / 3600.0)
        for cre, rev in review_pairs
        if rev is not None and cre is not None
    ]
    avg_hours = round(sum(hours_list) / len(hours_list), 2) if hours_list else None

    _, _, recent_requests = _get_user_normalized_requests(request, target, limit=5, offset=0)
    notes_count = StaffUserNote.objects.filter(user=target).count()

    return Response({
        'id': target.id,
        'username': target.username,
        'email': target.email,
        'user_type': target.user_type,
        'is_active': target.is_active,
        'is_verified': target.is_verified,
        'is_test_user': target.is_test_user,
        'date_joined': target.date_joined.isoformat() if target.date_joined else None,
        'last_login': target.last_login.isoformat() if target.last_login else None,
        'avatar': _build_user_avatar_url(request, target),
        'hi_rollin_username': latest_hr or None,
        'email_marketing_opt_in': bool(getattr(target, 'email_marketing_opt_in', False)),
        'streak': {
            'current_streak': streak_obj.current_streak,
            'receivable_bonus': f'{Decimal(streak_obj.receivable_bonus):.2f}',
            'last_awarded_at': streak_obj.last_awarded_at.isoformat() if streak_obj.last_awarded_at else None,
            'target_days': STREAK_TARGET_DAYS,
        },
        'rewards': {
            'lifetime_paid': f'{lifetime_paid:.2f}',
            'counts': counts,
            'avg_hours_to_approve': avg_hours,
        },
        'recent_requests': recent_requests,
        'notes_count': notes_count,
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def staff_user_requests_view(request, user_id):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff users can view member requests.'}, status=status.HTTP_403_FORBIDDEN)

    target = get_object_or_404(User, pk=user_id)
    limit = _parse_int_param(request.query_params.get('limit'), default=20, minimum=1, maximum=100)
    offset = _parse_int_param(request.query_params.get('offset'), default=0, minimum=0)

    total, next_offset, results = _get_user_normalized_requests(request, target, limit=limit, offset=offset)
    return Response({
        'count': total,
        'next_offset': next_offset,
        'results': results,
    })


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def staff_user_notes_view(request, user_id):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff users can manage member notes.'}, status=status.HTTP_403_FORBIDDEN)

    target = get_object_or_404(User, pk=user_id)

    if request.method == 'GET':
        notes = StaffUserNote.objects.filter(user=target).order_by('-created_at')
        return Response([
            {
                'id': note.id,
                'author_username': note.author_username or 'System',
                'body': note.body,
                'created_at': note.created_at.isoformat(),
            }
            for note in notes
        ])

    body = str(request.data.get('body') or '').strip()
    if not body:
        return Response({'error': 'Note body is required.'}, status=status.HTTP_400_BAD_REQUEST)
    if len(body) > 1000:
        return Response({'error': 'Note body must be 1000 characters or fewer.'}, status=status.HTTP_400_BAD_REQUEST)

    note = StaffUserNote.objects.create(
        user=target,
        author=request.user,
        author_username=request.user.username,
        body=body,
    )
    log_staff_action(
        request,
        StaffAuditLog.ACTION_NOTE_ADDED,
        target_type='user',
        target_id=str(target.id),
        target_label=target.username,
        detail=body[:255],
    )
    return Response(
        {
            'id': note.id,
            'author_username': note.author_username,
            'body': note.body,
            'created_at': note.created_at.isoformat(),
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def staff_user_deactivate_view(request, user_id):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff users can deactivate accounts.'}, status=status.HTTP_403_FORBIDDEN)

    target = get_object_or_404(User, pk=user_id)
    if target.id == request.user.id:
        return Response({'error': 'You cannot deactivate your own account.'}, status=status.HTTP_400_BAD_REQUEST)
    if target.user_type == 'staff':
        return Response({'error': 'Staff accounts cannot be deactivated from here.'}, status=status.HTTP_400_BAD_REQUEST)

    reason = str(request.data.get('reason') or '').strip()
    if not reason:
        return Response({'error': 'A deactivation reason is required.'}, status=status.HTTP_400_BAD_REQUEST)
    if len(reason) > 255:
        return Response({'error': 'Reason must be 255 characters or fewer.'}, status=status.HTTP_400_BAD_REQUEST)

    target.is_active = False
    target.save(update_fields=['is_active'])

    # Blacklist all outstanding refresh tokens so active sessions cannot refresh.
    for token in OutstandingToken.objects.filter(user=target):
        BlacklistedToken.objects.get_or_create(token=token)

    log_staff_action(
        request,
        StaffAuditLog.ACTION_USER_DEACTIVATED,
        target_type='user',
        target_id=str(target.id),
        target_label=target.username,
        detail=reason,
    )
    return Response({'id': target.id, 'is_active': False})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def staff_user_reactivate_view(request, user_id):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff users can reactivate accounts.'}, status=status.HTTP_403_FORBIDDEN)

    target = get_object_or_404(User, pk=user_id)
    target.is_active = True
    target.save(update_fields=['is_active'])

    log_staff_action(
        request,
        StaffAuditLog.ACTION_USER_REACTIVATED,
        target_type='user',
        target_id=str(target.id),
        target_label=target.username,
        detail='Account reactivated',
    )
    return Response({'id': target.id, 'is_active': True})


@api_view(['PATCH'])
@permission_classes([IsAuthenticated])
def staff_user_test_toggle_view(request, user_id):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff users can update test user status.'}, status=status.HTTP_403_FORBIDDEN)

    target = get_object_or_404(User, pk=user_id)
    if 'is_test_user' not in request.data or not isinstance(request.data.get('is_test_user'), bool):
        return Response({'error': 'is_test_user boolean is required.'}, status=status.HTTP_400_BAD_REQUEST)

    new_val = bool(request.data['is_test_user'])
    target.is_test_user = new_val
    target.save(update_fields=['is_test_user'])

    log_staff_action(
        request,
        StaffAuditLog.ACTION_USER_TEST_ON if new_val else StaffAuditLog.ACTION_USER_TEST_OFF,
        target_type='user',
        target_id=str(target.id),
        target_label=target.username,
        detail='Marked as test user' if new_val else 'Removed test user flag',
    )
    return Response({'id': target.id, 'is_test_user': new_val})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def staff_user_status_toggle_view(request, user_id):
    """
    Staff-only action endpoint to activate/deactivate a user (POST, body: { is_active }).
    Refuses self-deactivation and refuses changing staff accounts unless requester is superuser.
    """
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff users can change account status.'}, status=status.HTTP_403_FORBIDDEN)

    if 'is_active' not in request.data or not isinstance(request.data.get('is_active'), bool):
        return Response({'error': 'is_active boolean is required.'}, status=status.HTTP_400_BAD_REQUEST)

    target = get_object_or_404(User, pk=user_id)
    next_active = bool(request.data['is_active'])

    if target.id == request.user.id and not next_active:
        return Response({'error': 'You cannot deactivate your own account.'}, status=status.HTTP_400_BAD_REQUEST)
    if target.user_type == 'staff' and not request.user.is_superuser:
        return Response({'error': 'Only superusers can change the status of staff accounts.'}, status=status.HTTP_403_FORBIDDEN)

    reason = str(request.data.get('reason') or '').strip()[:255]
    target.is_active = next_active
    target.save(update_fields=['is_active'])

    if not next_active:
        for token in OutstandingToken.objects.filter(user=target):
            BlacklistedToken.objects.get_or_create(token=token)

    log_staff_action(
        request,
        StaffAuditLog.ACTION_USER_REACTIVATED if next_active else StaffAuditLog.ACTION_USER_DEACTIVATED,
        target_type='user',
        target_id=str(target.id),
        target_label=target.username,
        detail=reason or ('Account reactivated' if next_active else 'Account deactivated by staff'),
    )
    return Response({'id': target.id, 'is_active': target.is_active})
