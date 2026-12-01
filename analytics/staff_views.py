import csv
import io
from collections import Counter
from datetime import datetime, time, timedelta
from decimal import Decimal
from statistics import median

from django.db.models import Count, Min, Q, Sum
from django.db.models.functions import TruncDate
from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from points.models import PointsRedemptionRequest
from rewards.models import StreakRedemptionRequest
from .models import AnalyticsEvent, StaffAuditLog
from .views import count_unique_visitors, is_staff_user, parse_date_range, percent_change


ACTION_GROUP_MAP = {
    'redemptions': [
        StaffAuditLog.ACTION_REDEMPTION_APPROVED,
        StaffAuditLog.ACTION_REDEMPTION_REJECTED,
        StaffAuditLog.ACTION_REDEMPTION_COMPLETED,
    ],
    'users': [
        StaffAuditLog.ACTION_USER_DEACTIVATED,
        StaffAuditLog.ACTION_USER_REACTIVATED,
        StaffAuditLog.ACTION_USER_TEST_ON,
        StaffAuditLog.ACTION_USER_TEST_OFF,
        StaffAuditLog.ACTION_NOTE_ADDED,
    ],
    'announcements': [
        StaffAuditLog.ACTION_ANNOUNCEMENT_CREATED,
        StaffAuditLog.ACTION_ANNOUNCEMENT_UPDATED,
        StaffAuditLog.ACTION_ANNOUNCEMENT_DELETED,
        StaffAuditLog.ACTION_ANNOUNCEMENT_PUBLISHED,
    ],
    'posts': [
        StaffAuditLog.ACTION_POST_HIDDEN,
        StaffAuditLog.ACTION_POST_RESTORED,
        StaffAuditLog.ACTION_POST_PINNED,
        StaffAuditLog.ACTION_POST_UNPINNED,
        StaffAuditLog.ACTION_POST_DELETED,
    ],
}


def _parse_int(value, default, minimum=0, maximum=None):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(parsed, maximum)
    return parsed


def _parse_iso_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), '%Y-%m-%d').date()
    except ValueError:
        return None


def _filter_audit_queryset(request):
    qs = StaffAuditLog.objects.all()
    action_group = (request.query_params.get('action_group') or 'all').strip().lower()
    if action_group in ACTION_GROUP_MAP:
        qs = qs.filter(action__in=ACTION_GROUP_MAP[action_group])

    actor = (request.query_params.get('actor') or '').strip()
    if actor:
        qs = qs.filter(actor_username__iexact=actor)

    search = (request.query_params.get('search') or '').strip()
    if search:
        qs = qs.filter(
            Q(target_label__icontains=search)
            | Q(detail__icontains=search)
            | Q(actor_username__icontains=search)
        )

    tz = timezone.get_current_timezone()
    date_from = _parse_iso_date(request.query_params.get('date_from'))
    if date_from:
        qs = qs.filter(created_at__gte=timezone.make_aware(datetime.combine(date_from, time.min), tz))

    date_to = _parse_iso_date(request.query_params.get('date_to'))
    if date_to:
        qs = qs.filter(created_at__lte=timezone.make_aware(datetime.combine(date_to, time.max), tz))

    return qs.order_by('-created_at', '-id')


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def staff_activity_log_view(request):
    if not is_staff_user(request.user):
        return Response({'error': 'Only staff users can view the activity log.'}, status=status.HTTP_403_FORBIDDEN)

    qs = _filter_audit_queryset(request)
    limit = _parse_int(request.query_params.get('limit'), default=25, minimum=1, maximum=100)
    offset = _parse_int(request.query_params.get('offset'), default=0, minimum=0)

    total = qs.count()
    rows = list(qs[offset : offset + limit])
    next_offset = offset + limit if (offset + limit) < total else None

    return Response({
        'count': total,
        'next_offset': next_offset,
        'results': [
            {
                'id': row.id,
                'created_at': row.created_at.isoformat(),
                'actor_username': row.actor_username or 'System',
                'action': row.action,
                'action_label': row.get_action_display(),
                'target_type': row.target_type,
                'target_id': row.target_id,
                'target_label': row.target_label,
                'detail': row.detail,
            }
            for row in rows
        ],
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def staff_activity_log_export_view(request):
    if not is_staff_user(request.user):
        return Response({'error': 'Only staff users can export the activity log.'}, status=status.HTTP_403_FORBIDDEN)

    qs = _filter_audit_queryset(request)[:5000]

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(['ID', 'Timestamp', 'Staff', 'Action', 'Target Type', 'Target ID', 'Target', 'Detail'])
    for row in qs:
        writer.writerow([
            row.id,
            row.created_at.isoformat(),
            row.actor_username or 'System',
            row.get_action_display(),
            row.target_type,
            row.target_id,
            row.target_label,
            row.detail,
        ])

    response = HttpResponse(buffer.getvalue(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="staff-activity-log.csv"'
    return response


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def business_analytics_view(request):
    if not is_staff_user(request.user):
        return Response({'error': 'Only staff users can view business analytics.'}, status=status.HTTP_403_FORBIDDEN)

    start, end = parse_date_range(request)
    previous_start = start - (end - start)
    now = timezone.now()
    current_tz = timezone.get_current_timezone()

    # Completed redemptions in current & previous period (by completed_at)
    streak_completed_qs = StreakRedemptionRequest.objects.filter(
        status=StreakRedemptionRequest.STATUS_COMPLETED,
        completed_at__gte=start,
        completed_at__lt=end,
    )
    points_completed_qs = PointsRedemptionRequest.objects.filter(
        status=PointsRedemptionRequest.STATUS_COMPLETED,
        completed_at__gte=start,
        completed_at__lt=end,
    )

    streak_paid = streak_completed_qs.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
    points_paid = points_completed_qs.aggregate(total=Sum('hi_rollin_credit_amount'))['total'] or Decimal('0.00')
    paid_out_total = streak_paid + points_paid

    prev_streak_paid = (
        StreakRedemptionRequest.objects.filter(
            status=StreakRedemptionRequest.STATUS_COMPLETED,
            completed_at__gte=previous_start,
            completed_at__lt=start,
        ).aggregate(total=Sum('amount'))['total']
        or Decimal('0.00')
    )
    prev_points_paid = (
        PointsRedemptionRequest.objects.filter(
            status=PointsRedemptionRequest.STATUS_COMPLETED,
            completed_at__gte=previous_start,
            completed_at__lt=start,
        ).aggregate(total=Sum('hi_rollin_credit_amount'))['total']
        or Decimal('0.00')
    )
    prev_paid_total = prev_streak_paid + prev_points_paid

    # Requests created in range
    streak_in_range = StreakRedemptionRequest.objects.filter(created_at__gte=start, created_at__lt=end)
    points_in_range = PointsRedemptionRequest.objects.filter(created_at__gte=start, created_at__lt=end)

    requests_total = streak_in_range.count() + points_in_range.count()
    paid_count = streak_completed_qs.count() + points_completed_qs.count()

    streak_rejected_qs = streak_in_range.filter(status=StreakRedemptionRequest.STATUS_REJECTED)
    points_rejected_qs = points_in_range.filter(status=PointsRedemptionRequest.STATUS_REJECTED)
    rejected_count = streak_rejected_qs.count() + points_rejected_qs.count()

    # Approved + completed in range for approval rate & median approval hours
    approved_statuses = [StreakRedemptionRequest.STATUS_APPROVED, StreakRedemptionRequest.STATUS_COMPLETED]
    streak_approved_rows = list(
        streak_in_range.filter(status__in=approved_statuses).values_list('created_at', 'reviewed_at')
    )
    points_approved_rows = list(
        points_in_range.filter(status__in=approved_statuses).values_list('created_at', 'reviewed_at')
    )
    approved_or_completed_count = len(streak_approved_rows) + len(points_approved_rows)
    reviewed_total = approved_or_completed_count + rejected_count
    approval_rate = round((approved_or_completed_count / reviewed_total) * 100, 1) if reviewed_total else 0.0

    approval_hours = [
        max(0.0, (reviewed_at - created_at).total_seconds() / 3600.0)
        for created_at, reviewed_at in (streak_approved_rows + points_approved_rows)
        if reviewed_at is not None and created_at is not None
    ]
    median_hours_to_approve = round(median(approval_hours), 2) if approval_hours else None

    # Oldest currently waiting request across both tables
    oldest_streak_wait = (
        StreakRedemptionRequest.objects.filter(status__in=StreakRedemptionRequest.ACTIVE_STATUSES)
        .aggregate(oldest=Min('created_at'))['oldest']
    )
    oldest_points_wait = (
        PointsRedemptionRequest.objects.filter(status__in=PointsRedemptionRequest.ACTIVE_STATUSES)
        .aggregate(oldest=Min('created_at'))['oldest']
    )
    wait_candidates = [ts for ts in (oldest_streak_wait, oldest_points_wait) if ts is not None]
    oldest_waiting_hours = (
        round(max(0.0, (now - min(wait_candidates)).total_seconds() / 3600.0), 1)
        if wait_candidates
        else None
    )

    # Paid out by day (zero-filled)
    streak_daily = (
        streak_completed_qs.annotate(day=TruncDate('completed_at', tzinfo=current_tz))
        .values('day')
        .annotate(total=Sum('amount'))
    )
    points_daily = (
        points_completed_qs.annotate(day=TruncDate('completed_at', tzinfo=current_tz))
        .values('day')
        .annotate(total=Sum('hi_rollin_credit_amount'))
    )
    daily_totals = {}
    for row in streak_daily:
        if row['day']:
            daily_totals[row['day']] = daily_totals.get(row['day'], Decimal('0.00')) + (row['total'] or Decimal('0.00'))
    for row in points_daily:
        if row['day']:
            daily_totals[row['day']] = daily_totals.get(row['day'], Decimal('0.00')) + (row['total'] or Decimal('0.00'))

    paid_out_by_day = []
    cursor = timezone.localdate(start)
    end_date = timezone.localdate(end)
    while cursor <= end_date:
        paid_out_by_day.append({
            'date': cursor.isoformat(),
            'amount': f'{daily_totals.get(cursor, Decimal("0.00")):.2f}',
        })
        cursor += timedelta(days=1)

    # Funnel
    analytics_qs = AnalyticsEvent.objects.filter(created_at__gte=start, created_at__lt=end)
    visitors_count = count_unique_visitors(analytics_qs)
    registered_count = analytics_qs.filter(event_type=AnalyticsEvent.EVENT_REGISTER).count()
    returned_count = (
        analytics_qs.filter(event_type=AnalyticsEvent.EVENT_LOGIN, user_id__isnull=False)
        .values('user_id')
        .annotate(login_count=Count('id'))
        .filter(login_count__gte=2)
        .count()
    )
    requested_user_ids = set(streak_in_range.values_list('user_id', flat=True)) | set(
        points_in_range.values_list('user_id', flat=True)
    )
    paid_user_ids = set(streak_completed_qs.values_list('user_id', flat=True)) | set(
        points_completed_qs.values_list('user_id', flat=True)
    )

    funnel = [
        {'key': 'visitors', 'label': 'Visitors', 'count': visitors_count},
        {'key': 'registered', 'label': 'Registered', 'count': registered_count},
        {'key': 'returned', 'label': 'Returned (2+ logins)', 'count': returned_count},
        {'key': 'requested', 'label': 'Requested redemption', 'count': len(requested_user_ids)},
        {'key': 'paid', 'label': 'Paid out', 'count': len(paid_user_ids)},
    ]

    # Requests by source
    source_counts_raw = dict(
        streak_in_range.values('source').annotate(c=Count('id')).values_list('source', 'c')
    )
    requests_by_source = [
        {
            'source': 'login_streak',
            'label': 'Login Streak',
            'count': source_counts_raw.get(StreakRedemptionRequest.SOURCE_LOGIN_STREAK, 0),
        },
        {
            'source': 'scratch_bonus',
            'label': 'Scratch Bonus',
            'count': source_counts_raw.get(StreakRedemptionRequest.SOURCE_SCRATCH_BONUS, 0),
        },
        {
            'source': 'win_bonus',
            'label': 'Win Bonus',
            'count': source_counts_raw.get(StreakRedemptionRequest.SOURCE_WIN_BONUS, 0),
        },
        {
            'source': 'points',
            'label': 'Points',
            'count': points_in_range.count(),
        },
    ]

    # Top 5 rejection reasons (normalized by trim+lowercase, display most common original casing)
    raw_reasons = list(streak_rejected_qs.values_list('staff_note', flat=True)) + list(
        points_rejected_qs.values_list('staff_note', flat=True)
    )
    reason_groups = {}
    for note in raw_reasons:
        cleaned = (note or '').strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        reason_groups.setdefault(key, Counter())[cleaned] += 1

    rejection_reasons = [
        {
            'reason': counter.most_common(1)[0][0],
            'count': sum(counter.values()),
        }
        for _, counter in sorted(
            reason_groups.items(),
            key=lambda pair: (-sum(pair[1].values()), pair[0]),
        )[:5]
    ]

    return Response({
        'range': {
            'start': start.isoformat(),
            'end': end.isoformat(),
            'days': (end - start).days,
        },
        'kpis': {
            'paid_out': f'{paid_out_total:.2f}',
            'requests_total': requests_total,
            'paid_count': paid_count,
            'rejected_count': rejected_count,
            'median_hours_to_approve': median_hours_to_approve,
            'oldest_waiting_hours': oldest_waiting_hours,
            'approval_rate': approval_rate,
            'paid_out_change_percent': percent_change(float(prev_paid_total), float(paid_out_total)),
        },
        'paid_out_by_day': paid_out_by_day,
        'funnel': funnel,
        'requests_by_source': requests_by_source,
        'rejection_reasons': rejection_reasons,
    })
