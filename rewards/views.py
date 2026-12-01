from datetime import datetime, time
from decimal import Decimal
from django.db import IntegrityError, transaction
from django.db.models import Count, Min, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from points.models import PointsRedemptionRequest
from analytics.audit import log_staff_action
from analytics.models import StaffAuditLog
from .models import (
    LoginStreakEntry,
    ScratchRewardClaim,
    StreakRedemptionRequest,
    STREAK_REWARD_AMOUNT,
    STREAK_TARGET_DAYS,
)
from .serializers import (
    LoginStreakStatusSerializer,
    RedemptionCreateSerializer,
    RedemptionStatusUpdateSerializer,
    ScratchRedemptionCreateSerializer,
    StreakRedemptionRequestSerializer,
)
from .services import (
    clear_streak_after_redemption,
    expire_stale_streak,
    record_daily_visit,
)


def _is_staff_user(user):
    return bool(user and user.is_authenticated and getattr(user, 'user_type', None) == 'staff')


EXTERNAL_REDEMPTION_SOURCES = {
    'scratch': {
        'request_source': StreakRedemptionRequest.SOURCE_SCRATCH_BONUS,
        'label': 'Scratch bonus',
    },
    'win': {
        'request_source': StreakRedemptionRequest.SOURCE_WIN_BONUS,
        'label': 'Win bonus',
    },
}


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def streak_status_view(request):
    streak = expire_stale_streak(request.user)
    return Response(LoginStreakStatusSerializer(streak).data)


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def record_streak_visit_view(request):
    streak = record_daily_visit(request.user)
    if not streak:
        return Response({'error': 'Only players can build visit streaks.'}, status=status.HTTP_403_FORBIDDEN)
    return Response(LoginStreakStatusSerializer(streak).data)


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def create_scratch_redemption_view(request):
    if getattr(request.user, 'user_type', None) != 'player':
        return Response({'error': 'Only players can confirm bonus redemptions.'}, status=status.HTTP_403_FORBIDDEN)

    serializer = ScratchRedemptionCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    with transaction.atomic():
        source = serializer.validated_data['source']
        source_config = EXTERNAL_REDEMPTION_SOURCES[source]
        active_request = (
            StreakRedemptionRequest.objects
            .select_for_update()
            .filter(
                user=request.user,
                source=source_config['request_source'],
                status__in=StreakRedemptionRequest.ACTIVE_STATUSES,
            )
            .first()
        )
        if active_request:
            return Response(
                {'error': f"You already have a {source_config['label'].lower()} request in progress."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        source_payload = serializer.validated_data.get('query_params', {})
        redemption = StreakRedemptionRequest.objects.create(
            user=request.user,
            source=source_config['request_source'],
            amount=serializer.validated_data['amount'],
            hi_rollin_username=serializer.validated_data['hi_rollin_username'],
            note=f"{source_config['label']} redemption from {source}.",
            source_payload={
                **source_payload,
                'source': source,
                'reward_id': serializer.validated_data['reward_id'],
                'expires': str(serializer.validated_data['expires']),
            },
        )
        try:
            ScratchRewardClaim.objects.create(
                user=request.user,
                redemption_request=redemption,
                reward_id=serializer.validated_data['reward_id'],
                source=source,
                amount=serializer.validated_data['amount'],
                expires_at=serializer.validated_data['expires_at'],
                signature=serializer.validated_data['signature'],
                source_payload=source_payload,
            )
        except IntegrityError:
            transaction.set_rollback(True)
            return Response(
                {'error': 'This reward has already been redeemed.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

    return Response(StreakRedemptionRequestSerializer(redemption).data, status=status.HTTP_201_CREATED)


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def create_redemption_request_view(request):
    if getattr(request.user, 'user_type', None) != 'player':
        return Response({'error': 'Only players can request streak redemptions.'}, status=status.HTTP_403_FORBIDDEN)

    serializer = RedemptionCreateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    with transaction.atomic():
        streak = expire_stale_streak(request.user)
        if streak.receivable_bonus < STREAK_REWARD_AMOUNT:
            return Response({'error': 'No streak bonus is currently available to redeem.'}, status=status.HTTP_400_BAD_REQUEST)

        active_request = (
            StreakRedemptionRequest.objects
            .select_for_update()
            .filter(
                user=request.user,
                source=StreakRedemptionRequest.SOURCE_LOGIN_STREAK,
                status__in=StreakRedemptionRequest.ACTIVE_STATUSES,
            )
            .first()
        )
        if active_request:
            return Response(
                {'error': 'You already have a redeem request in progress.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        redeem_request = StreakRedemptionRequest.objects.create(
            user=request.user,
            source=StreakRedemptionRequest.SOURCE_LOGIN_STREAK,
            amount=streak.receivable_bonus,
            hi_rollin_username=serializer.validated_data['hi_rollin_username'],
            note=serializer.validated_data.get('note', ''),
        )

    return Response(StreakRedemptionRequestSerializer(redeem_request).data, status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def redemption_request_list_view(request):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff can view redemption requests.'}, status=status.HTTP_403_FORBIDDEN)

    queryset = StreakRedemptionRequest.objects.select_related('user', 'reviewed_by').all()
    status_filter = request.query_params.get('status')
    if status_filter:
        queryset = queryset.filter(status=status_filter)
    source_filter = request.query_params.get('source')
    if source_filter:
        queryset = queryset.filter(source=source_filter)
    return Response(StreakRedemptionRequestSerializer(queryset, many=True).data)


@api_view(['PATCH'])
@permission_classes([permissions.IsAuthenticated])
def redemption_request_update_view(request, request_id):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff can update redemption requests.'}, status=status.HTTP_403_FORBIDDEN)

    serializer = RedemptionStatusUpdateSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    new_status = serializer.validated_data['status']
    staff_note = serializer.validated_data.get('staff_note', '')

    with transaction.atomic():
        redeem_request = (
            StreakRedemptionRequest.objects
            .select_for_update()
            .select_related('user')
        )
        redeem_request = get_object_or_404(redeem_request, pk=request_id)

        if redeem_request.status == StreakRedemptionRequest.STATUS_COMPLETED:
            return Response({'error': 'This request is already completed.'}, status=status.HTTP_400_BAD_REQUEST)
        if redeem_request.status == StreakRedemptionRequest.STATUS_REJECTED:
            return Response({'error': 'This request is already rejected.'}, status=status.HTTP_400_BAD_REQUEST)
        if redeem_request.status == StreakRedemptionRequest.STATUS_PENDING and new_status == StreakRedemptionRequest.STATUS_COMPLETED:
            return Response({'error': 'Approve this request before completing it.'}, status=status.HTTP_400_BAD_REQUEST)
        if redeem_request.status == StreakRedemptionRequest.STATUS_APPROVED and new_status != StreakRedemptionRequest.STATUS_COMPLETED:
            return Response({'error': 'Approved requests can only be completed.'}, status=status.HTTP_400_BAD_REQUEST)
        if new_status == StreakRedemptionRequest.STATUS_COMPLETED and redeem_request.status != StreakRedemptionRequest.STATUS_APPROVED:
            return Response({'error': 'This request cannot be completed.'}, status=status.HTTP_400_BAD_REQUEST)
        if (
            new_status == StreakRedemptionRequest.STATUS_COMPLETED
            and redeem_request.source == StreakRedemptionRequest.SOURCE_LOGIN_STREAK
        ):
            streak = expire_stale_streak(redeem_request.user)
            if streak.receivable_bonus < redeem_request.amount:
                return Response(
                    {'error': 'This player no longer has an active 7-day streak bonus.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        redeem_request.mark_reviewed(request.user, new_status, staff_note)
        redeem_request.save(update_fields=['status', 'staff_note', 'reviewed_by', 'reviewed_at', 'completed_at', 'updated_at'])

        if (
            new_status == StreakRedemptionRequest.STATUS_COMPLETED
            and redeem_request.source == StreakRedemptionRequest.SOURCE_LOGIN_STREAK
        ):
            clear_streak_after_redemption(redeem_request.user)

    audit_action_map = {
        StreakRedemptionRequest.STATUS_APPROVED: StaffAuditLog.ACTION_REDEMPTION_APPROVED,
        StreakRedemptionRequest.STATUS_REJECTED: StaffAuditLog.ACTION_REDEMPTION_REJECTED,
        StreakRedemptionRequest.STATUS_COMPLETED: StaffAuditLog.ACTION_REDEMPTION_COMPLETED,
    }
    audit_action = audit_action_map.get(new_status)
    if audit_action:
        detail_parts = [f'${Decimal(redeem_request.amount):.2f}']
        if new_status == StreakRedemptionRequest.STATUS_REJECTED and staff_note:
            detail_parts.append(staff_note)
        log_staff_action(
            request,
            audit_action,
            target_type='redemption',
            target_id=f'streak-{redeem_request.id}',
            target_label=f'{redeem_request.user.username} · {redeem_request.get_source_display()}',
            detail=' — '.join(detail_parts),
            kind='streak',
            amount=f'{Decimal(redeem_request.amount):.2f}',
            status=new_status,
        )

    return Response(StreakRedemptionRequestSerializer(redeem_request).data)


VALID_REQUEST_STATUSES = {'pending', 'approved', 'completed', 'rejected', 'needs_action'}
STREAK_SOURCES = {
    StreakRedemptionRequest.SOURCE_LOGIN_STREAK,
    StreakRedemptionRequest.SOURCE_SCRATCH_BONUS,
    StreakRedemptionRequest.SOURCE_WIN_BONUS,
}
VALID_REQUEST_SOURCES = STREAK_SOURCES | {'points'}


def _parse_int_param(value, default, minimum=0, maximum=None):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(parsed, maximum)
    return parsed


def _build_user_avatar_url(request, user):
    if not user:
        return None
    avatar = (
        getattr(user, 'profile_thumbnail', None)
        or getattr(user, 'avatar', None)
        or getattr(user, 'profile_picture', None)
    )
    if not avatar:
        return None
    try:
        url = avatar.url
    except ValueError:
        return None
    return request.build_absolute_uri(url)


def _compute_streak_verification(obj, user_entries):
    if obj.source != StreakRedemptionRequest.SOURCE_LOGIN_STREAK:
        return (
            {
                'target_days': STREAK_TARGET_DAYS,
                'record_count': 0,
                'is_consecutive': False,
                'start_date': None,
                'end_date': None,
            },
            [],
        )

    requested_date = obj.created_at.date()
    matching = [entry for entry in user_entries if entry.login_date <= requested_date][:STREAK_TARGET_DAYS]
    matching.reverse()
    dates = [entry.login_date for entry in matching]
    is_consecutive = len(dates) >= STREAK_TARGET_DAYS and all(
        (dates[idx] - dates[idx - 1]).days == 1
        for idx in range(1, len(dates))
    )
    summary = {
        'target_days': STREAK_TARGET_DAYS,
        'record_count': len(matching),
        'is_consecutive': is_consecutive,
        'start_date': dates[0].isoformat() if dates else None,
        'end_date': dates[-1].isoformat() if dates else None,
    }
    entries_payload = [
        {
            'id': entry.id,
            'login_date': entry.login_date.isoformat(),
            'created_at': entry.created_at.isoformat(),
        }
        for entry in matching
    ]
    return summary, entries_payload


def _serialize_unified_request(request, kind, obj, now, entries_by_user):
    user = obj.user
    user_payload = {
        'id': user.id,
        'username': user.username,
        'email': user.email,
        'avatar': _build_user_avatar_url(request, user),
    }
    reviewed_by = obj.reviewed_by.username if obj.reviewed_by_id and obj.reviewed_by else None
    age_seconds = max(0, int((now - obj.created_at).total_seconds()))

    if kind == 'streak':
        verification_summary, verification_entries = _compute_streak_verification(
            obj,
            entries_by_user.get(obj.user_id, []),
        )
        return {
            'key': f'streak-{obj.id}',
            'kind': 'streak',
            'id': obj.id,
            'source': obj.source,
            'source_label': obj.get_source_display(),
            'status': obj.status,
            'status_label': obj.get_status_display(),
            'amount': f'{Decimal(obj.amount):.2f}',
            'unit': 'usd',
            'user': user_payload,
            'hi_rollin_username': obj.hi_rollin_username or '',
            'note': obj.note or '',
            'staff_note': obj.staff_note or '',
            'reviewed_by': reviewed_by,
            'reviewed_at': obj.reviewed_at.isoformat() if obj.reviewed_at else None,
            'completed_at': obj.completed_at.isoformat() if obj.completed_at else None,
            'created_at': obj.created_at.isoformat(),
            'age_seconds': age_seconds,
            'verification_summary': verification_summary,
            'detail': {
                'verification_entries': verification_entries,
                'source_payload': obj.source_payload or {},
            },
        }

    # Points redemption
    if obj.hi_rollin_credit_amount is not None:
        amount_str = f'{Decimal(obj.hi_rollin_credit_amount):.2f}'
        unit = 'usd'
    else:
        amount_str = f'{Decimal(obj.points_amount):.2f}'
        unit = 'pts'

    return {
        'key': f'points-{obj.id}',
        'kind': 'points',
        'id': obj.id,
        'source': 'points',
        'source_label': 'Points',
        'status': obj.status,
        'status_label': obj.get_status_display(),
        'amount': amount_str,
        'unit': unit,
        'user': user_payload,
        'hi_rollin_username': '',
        'note': obj.note or '',
        'staff_note': obj.staff_note or '',
        'reviewed_by': reviewed_by,
        'reviewed_at': obj.reviewed_at.isoformat() if obj.reviewed_at else None,
        'completed_at': obj.completed_at.isoformat() if obj.completed_at else None,
        'created_at': obj.created_at.isoformat(),
        'age_seconds': age_seconds,
        'verification_summary': None,
        'detail': {
            'points_amount': obj.points_amount,
            'reward_description': obj.reward_description or '',
            'conversion_rate_snapshot': (
                f'{Decimal(obj.conversion_rate_snapshot):.4f}'
                if obj.conversion_rate_snapshot is not None
                else None
            ),
            'hi_rollin_credit_amount': (
                f'{Decimal(obj.hi_rollin_credit_amount):.2f}'
                if obj.hi_rollin_credit_amount is not None
                else None
            ),
        },
    }


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def staff_requests_view(request):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff can view redemption requests.'}, status=status.HTTP_403_FORBIDDEN)

    now = timezone.now()
    current_tz = timezone.get_current_timezone()
    today_start = timezone.make_aware(datetime.combine(timezone.localdate(now), time.min), current_tz)

    status_param = (request.query_params.get('status') or 'needs_action').strip().lower()
    if status_param not in VALID_REQUEST_STATUSES:
        status_param = 'needs_action'

    source_param = (request.query_params.get('source') or '').strip().lower()
    search_param = (request.query_params.get('search') or '').strip()
    ordering_param = (request.query_params.get('ordering') or 'oldest').strip().lower()
    newest_first = ordering_param == 'newest'

    limit = _parse_int_param(request.query_params.get('limit'), default=20, minimum=1, maximum=100)
    offset = _parse_int_param(request.query_params.get('offset'), default=0, minimum=0)

    # Global counts block (independent of active tab/search filters)
    streak_agg = StreakRedemptionRequest.objects.aggregate(
        pending=Count('id', filter=Q(status=StreakRedemptionRequest.STATUS_PENDING)),
        approved=Count('id', filter=Q(status=StreakRedemptionRequest.STATUS_APPROVED)),
        completed_today=Count(
            'id',
            filter=Q(status=StreakRedemptionRequest.STATUS_COMPLETED, completed_at__gte=today_start),
        ),
        rejected_today=Count(
            'id',
            filter=Q(status=StreakRedemptionRequest.STATUS_REJECTED)
            & (Q(reviewed_at__gte=today_start) | Q(reviewed_at__isnull=True, updated_at__gte=today_start)),
        ),
        login_streak=Count(
            'id',
            filter=Q(
                source=StreakRedemptionRequest.SOURCE_LOGIN_STREAK,
                status__in=StreakRedemptionRequest.ACTIVE_STATUSES,
            ),
        ),
        scratch_bonus=Count(
            'id',
            filter=Q(
                source=StreakRedemptionRequest.SOURCE_SCRATCH_BONUS,
                status__in=StreakRedemptionRequest.ACTIVE_STATUSES,
            ),
        ),
        win_bonus=Count(
            'id',
            filter=Q(
                source=StreakRedemptionRequest.SOURCE_WIN_BONUS,
                status__in=StreakRedemptionRequest.ACTIVE_STATUSES,
            ),
        ),
        amount_awaiting=Sum('amount', filter=Q(status__in=StreakRedemptionRequest.ACTIVE_STATUSES)),
        oldest_needs_action=Min('created_at', filter=Q(status__in=StreakRedemptionRequest.ACTIVE_STATUSES)),
    )

    points_agg = PointsRedemptionRequest.objects.aggregate(
        pending=Count('id', filter=Q(status=PointsRedemptionRequest.STATUS_PENDING)),
        approved=Count('id', filter=Q(status=PointsRedemptionRequest.STATUS_APPROVED)),
        completed_today=Count(
            'id',
            filter=Q(status=PointsRedemptionRequest.STATUS_COMPLETED, completed_at__gte=today_start),
        ),
        rejected_today=Count(
            'id',
            filter=Q(status=PointsRedemptionRequest.STATUS_REJECTED)
            & (Q(reviewed_at__gte=today_start) | Q(reviewed_at__isnull=True, updated_at__gte=today_start)),
        ),
        amount_awaiting=Sum(
            'hi_rollin_credit_amount',
            filter=Q(status__in=PointsRedemptionRequest.ACTIVE_STATUSES),
        ),
        oldest_needs_action=Min('created_at', filter=Q(status__in=PointsRedemptionRequest.ACTIVE_STATUSES)),
    )

    oldest_candidates = [
        ts for ts in (streak_agg['oldest_needs_action'], points_agg['oldest_needs_action']) if ts is not None
    ]
    oldest_needs_action_at = min(oldest_candidates).isoformat() if oldest_candidates else None

    amount_awaiting_total = (streak_agg['amount_awaiting'] or Decimal('0.00')) + (
        points_agg['amount_awaiting'] or Decimal('0.00')
    )

    counts_block = {
        'pending': (streak_agg['pending'] or 0) + (points_agg['pending'] or 0),
        'approved': (streak_agg['approved'] or 0) + (points_agg['approved'] or 0),
        'completed_today': (streak_agg['completed_today'] or 0) + (points_agg['completed_today'] or 0),
        'rejected_today': (streak_agg['rejected_today'] or 0) + (points_agg['rejected_today'] or 0),
        'by_source': {
            'login_streak': streak_agg['login_streak'] or 0,
            'scratch_bonus': streak_agg['scratch_bonus'] or 0,
            'win_bonus': streak_agg['win_bonus'] or 0,
            'points': (points_agg['pending'] or 0) + (points_agg['approved'] or 0),
        },
        'amount_awaiting': f'{amount_awaiting_total:.2f}',
    }

    # Filtered querysets
    include_streak = not source_param or source_param in STREAK_SOURCES
    include_points = not source_param or source_param == 'points'
    order_field = '-created_at' if newest_first else 'created_at'
    id_order = '-id' if newest_first else 'id'
    fetch_cap = offset + limit

    streak_count = 0
    streak_rows = []
    if include_streak:
        streak_qs = StreakRedemptionRequest.objects.select_related('user', 'reviewed_by')
        if status_param == 'needs_action':
            streak_qs = streak_qs.filter(status__in=StreakRedemptionRequest.ACTIVE_STATUSES)
        else:
            streak_qs = streak_qs.filter(status=status_param)
        if source_param in STREAK_SOURCES:
            streak_qs = streak_qs.filter(source=source_param)
        if search_param:
            streak_qs = streak_qs.filter(
                Q(user__username__icontains=search_param)
                | Q(user__email__icontains=search_param)
                | Q(hi_rollin_username__icontains=search_param)
            )
        streak_count = streak_qs.count()
        streak_rows = list(streak_qs.order_by(order_field, id_order)[:fetch_cap])

    points_count = 0
    points_rows = []
    if include_points:
        points_qs = PointsRedemptionRequest.objects.select_related('user', 'reviewed_by')
        if status_param == 'needs_action':
            points_qs = points_qs.filter(status__in=PointsRedemptionRequest.ACTIVE_STATUSES)
        else:
            points_qs = points_qs.filter(status=status_param)
        if search_param:
            points_qs = points_qs.filter(
                Q(user__username__icontains=search_param)
                | Q(user__email__icontains=search_param)
            )
        points_count = points_qs.count()
        points_rows = list(points_qs.order_by(order_field, id_order)[:fetch_cap])

    total_count = streak_count + points_count
    merged = [('streak', row) for row in streak_rows] + [('points', row) for row in points_rows]
    merged.sort(key=lambda pair: (pair[1].created_at, pair[0], pair[1].id), reverse=newest_first)
    page_slice = merged[offset : offset + limit]

    # Batch-fetch LoginStreakEntry rows for login_streak items in this page (zero N+1)
    streak_user_ids = {
        row.user_id
        for kind, row in page_slice
        if kind == 'streak' and row.source == StreakRedemptionRequest.SOURCE_LOGIN_STREAK
    }
    entries_by_user = {}
    if streak_user_ids:
        for entry in (
            LoginStreakEntry.objects.filter(user_id__in=streak_user_ids)
            .order_by('-login_date', '-created_at')
        ):
            entries_by_user.setdefault(entry.user_id, []).append(entry)

    results = [
        _serialize_unified_request(request, kind, row, now, entries_by_user)
        for kind, row in page_slice
    ]
    next_offset = offset + limit if (offset + limit) < total_count else None

    return Response({
        'count': total_count,
        'next_offset': next_offset,
        'counts': counts_block,
        'oldest_needs_action_at': oldest_needs_action_at,
        'results': results,
    })
