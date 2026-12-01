"""
Read-only leaderboard aggregation and caching services.

Eligibility rules (applied identically across all boards):
- Only active, non-test, non-staff, non-superuser player accounts
  (is_active=True, user_type='player', is_test_user=False, is_staff=False,
  is_superuser=False) are ranked.
- Only players with score > 0 appear on a board.

Privacy rules:
- Leaderboard entries expose ONLY rank, user_id, username, public avatar URL,
  overall XP rank tier (tier_slug, tier_label), score, and (for the wins board)
  game slug + achieved_at.
- Never include reward-point balances, wagers, payouts, emails, or private
  account fields.
"""

from datetime import datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import Count, F, Min, Sum
from django.utils import timezone

from chat_project.url_utils import build_public_absolute_uri
from xp.models import XPAction, XPBalance, XPLedgerEntry
from xp.ranks import rank_for_xp

User = get_user_model()

VALID_BOARDS = ('xp', 'wins', 'activity')
VALID_PERIODS = ('all', 'month', 'week')
VALID_GAMES = ('plinko', 'slots', 'rocket', 'hilo')

TOP_LIMIT = 50
CACHE_TTL_SECONDS = 60

ELIGIBLE_USER_FILTER = {
    'is_active': True,
    'user_type': 'player',
    'is_test_user': False,
    'is_staff': False,
    'is_superuser': False,
}


def _eligible_user_prefix_filter(prefix='user__'):
    return {f'{prefix}{k}': v for k, v in ELIGIBLE_USER_FILTER.items()}


def is_eligible_player(user):
    """Return True if the user is eligible to appear on leaderboards."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    return (
        bool(user.is_active)
        and getattr(user, 'user_type', None) == 'player'
        and not bool(getattr(user, 'is_test_user', False))
        and not bool(user.is_staff)
        and not bool(user.is_superuser)
    )


def get_period_window(period, *, now=None):
    """
    Compute (period_start, resets_at) in the same local timezone used by
    challenges (XPAction.challenge_window / challenge_resets_at).

    - 'all': (None, None)
    - 'week': Monday 00:00 local time -> next Monday 00:00 local time
      (reuses XPAction.challenge_window / challenge_resets_at directly)
    - 'month': 1st of current month 00:00 local time -> 1st of next month 00:00
    """
    if period == 'all':
        return None, None

    now = now or timezone.now()
    if period == 'week':
        weekly_probe = XPAction(challenge_period=XPAction.PERIOD_WEEKLY)
        start, _ = weekly_probe.challenge_window(now=now)
        resets_at = weekly_probe.challenge_resets_at(now=now)
        return start, resets_at

    local_now = timezone.localtime(now)
    month_start = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if month_start.month == 12:
        next_month_start = month_start.replace(year=month_start.year + 1, month=1)
    else:
        next_month_start = month_start.replace(month=month_start.month + 1)
    return month_start, next_month_start


def _format_decimal_score(value):
    return f'{Decimal(value):.2f}'


def _build_xp_rows(period_start):
    user_filters = _eligible_user_prefix_filter('user__')
    if period_start is None:
        qs = (
            XPBalance.objects
            .filter(total_xp__gt=0, **user_filters)
            .values_list('user_id', 'total_xp')
            .order_by('-total_xp', 'user_id')
        )
        return [(uid, int(total_xp), None, None) for uid, total_xp in qs]

    qs = (
        XPLedgerEntry.objects
        .filter(
            entry_type=XPLedgerEntry.ENTRY_EARN,
            created_at__gte=period_start,
            **user_filters,
        )
        .values('user_id')
        .annotate(score=Sum('delta'))
        .filter(score__gt=0)
        .order_by('-score', 'user_id')
        .values_list('user_id', 'score')
    )
    return [(uid, int(score), None, None) for uid, score in qs]


def _query_best_game_wins(model_cls, mult_field, extra_filter, period_start):
    """
    Return {user_id: (best_multiplier_decimal, earliest_achieved_at)} for one
    game table using a single grouped query.
    """
    qs = model_cls.objects.filter(
        **_eligible_user_prefix_filter('user__'),
        **extra_filter,
        **{f'{mult_field}__gt': 0},
    )
    if period_start is not None:
        qs = qs.filter(created_at__gte=period_start)

    grouped = (
        qs.values('user_id', mult_field)
        .annotate(earliest_at=Min('created_at'))
        .order_by('user_id', f'-{mult_field}', 'earliest_at')
    )

    best_by_user = {}
    for row in grouped:
        uid = row['user_id']
        if uid not in best_by_user:
            best_by_user[uid] = (Decimal(row[mult_field]), row['earliest_at'])
    return best_by_user


def _build_wins_rows(period_start, game):
    from hilo.models import HiLoRound
    from plinko.models import PlinkoRound
    from rocket.models import RocketRound
    from slots.models import SlotRound

    game_specs = {
        'plinko': (PlinkoRound, 'multiplier', {'payout_amount__gt': F('wager_amount')}),
        'slots': (SlotRound, 'total_multiplier', {'payout_amount__gt': 0}),
        'rocket': (
            RocketRound,
            'cashout_multiplier',
            {'status': RocketRound.STATUS_CASHED_OUT, 'cashout_multiplier__isnull': False},
        ),
        'hilo': (HiLoRound, 'multiplier', {'status': HiLoRound.STATUS_CASHED_OUT}),
    }

    selected_games = [game] if game else list(VALID_GAMES)
    merged = {}  # user_id -> (multiplier, achieved_at, game_slug)

    for slug in selected_games:
        model_cls, mult_field, extra_filter = game_specs[slug]
        per_game = _query_best_game_wins(model_cls, mult_field, extra_filter, period_start)
        for uid, (mult, achieved_at) in per_game.items():
            prev = merged.get(uid)
            if prev is None:
                merged[uid] = (mult, achieved_at, slug)
            else:
                prev_mult, prev_at, _ = prev
                if mult > prev_mult or (mult == prev_mult and achieved_at < prev_at):
                    merged[uid] = (mult, achieved_at, slug)

    rows = [
        (uid, mult, slug, achieved_at)
        for uid, (mult, achieved_at, slug) in merged.items()
        if mult > 0
    ]
    rows.sort(key=lambda r: (-r[1], r[3], r[0]))
    return rows


def _build_activity_rows(period_start):
    from hilo.models import HiLoRound
    from plinko.models import PlinkoRound
    from rocket.models import RocketRound
    from slots.models import SlotRound

    user_filters = _eligible_user_prefix_filter('user__')
    counts = {}

    queries = [
        PlinkoRound.objects.filter(**user_filters),
        SlotRound.objects.filter(**user_filters),
        RocketRound.objects.filter(**user_filters).exclude(status=RocketRound.STATUS_ACTIVE),
        HiLoRound.objects.filter(**user_filters).exclude(status=HiLoRound.STATUS_ACTIVE),
    ]

    for qs in queries:
        if period_start is not None:
            qs = qs.filter(created_at__gte=period_start)
        for uid, count in qs.values('user_id').annotate(c=Count('id')).values_list('user_id', 'c'):
            counts[uid] = counts.get(uid, 0) + int(count)

    rows = [(uid, total, None, None) for uid, total in counts.items() if total > 0]
    rows.sort(key=lambda r: (-r[1], r[0]))
    return rows


def _get_cached_ranked_rows(board, period_start, game):
    effective_game = game if board == 'wins' else None
    window_key = period_start.isoformat() if period_start else 'all'
    cache_key = f'leaderboards:v1:{board}:{effective_game or "all"}:{window_key}'

    rows = cache.get(cache_key)
    if rows is None:
        if board == 'xp':
            rows = _build_xp_rows(period_start)
        elif board == 'wins':
            rows = _build_wins_rows(period_start, effective_game)
        else:
            rows = _build_activity_rows(period_start)
        cache.set(cache_key, rows, CACHE_TTL_SECONDS)
    return rows


def _resolve_avatar_url(user, request):
    field = user.profile_thumbnail or user.profile_picture
    if not field:
        return None
    return build_public_absolute_uri(request, field.url)


def _format_entry(rank, row, user_map, xp_map, board, request):
    uid, raw_score, game_slug, achieved_at = row
    user_obj = user_map[uid]
    overall_xp = xp_map.get(uid, 0)
    tier = rank_for_xp(overall_xp)

    score = _format_decimal_score(raw_score) if board == 'wins' else int(raw_score)
    achieved_iso = achieved_at.isoformat() if isinstance(achieved_at, datetime) else achieved_at

    return {
        'rank': rank,
        'user_id': uid,
        'username': user_obj.username,
        'avatar': _resolve_avatar_url(user_obj, request),
        'tier_slug': tier.slug,
        'tier_label': tier.label,
        'score': score,
        'game': game_slug,
        'achieved_at': achieved_iso,
    }


def _compute_gap_to_next(board, above_score, my_score):
    if board == 'wins':
        diff = Decimal(above_score) - Decimal(my_score)
        gap = diff if diff > 0 else Decimal('0.01')
        return _format_decimal_score(gap)
    diff = int(above_score) - int(my_score)
    return diff if diff > 0 else 1


def get_leaderboard(*, board, period, game, caller, request, now=None):
    """Build the full API response payload for GET /api/leaderboards/."""
    effective_game = game if board == 'wins' else None
    period_start, resets_at = get_period_window(period, now=now)
    all_rows = _get_cached_ranked_rows(board, period_start, effective_game)

    total = len(all_rows)
    top_rows = all_rows[:TOP_LIMIT]

    caller_eligible = is_eligible_player(caller)
    caller_index = None
    if caller_eligible:
        for idx, row in enumerate(all_rows):
            if row[0] == caller.id:
                caller_index = idx
                break

    needed_user_ids = {row[0] for row in top_rows}
    if caller_index is not None:
        needed_user_ids.add(all_rows[caller_index][0])

    user_map = {}
    xp_map = {}
    if needed_user_ids:
        users = User.objects.filter(id__in=needed_user_ids).only(
            'id', 'username', 'profile_thumbnail', 'profile_picture',
        )
        user_map = {u.id: u for u in users}
        xp_map = dict(
            XPBalance.objects
            .filter(user_id__in=needed_user_ids)
            .values_list('user_id', 'total_xp')
        )

    entries = [
        _format_entry(idx + 1, row, user_map, xp_map, board, request)
        for idx, row in enumerate(top_rows)
        if row[0] in user_map
    ]

    me_payload = None
    if caller_eligible:
        if caller_index is None:
            me_payload = {
                'rank': None,
                'score': _format_decimal_score(0) if board == 'wins' else 0,
                'gap_to_next': None,
                'entry': None,
            }
        else:
            caller_rank = caller_index + 1
            caller_row = all_rows[caller_index]
            caller_entry = _format_entry(caller_rank, caller_row, user_map, xp_map, board, request)
            if caller_rank == 1:
                gap_to_next = None
            else:
                above_row = all_rows[caller_index - 1]
                gap_to_next = _compute_gap_to_next(board, above_row[1], caller_row[1])
            me_payload = {
                'rank': caller_rank,
                'score': caller_entry['score'],
                'gap_to_next': gap_to_next,
                'entry': caller_entry,
            }

    return {
        'board': board,
        'period': period,
        'game': effective_game,
        'period_start': period_start.isoformat() if period_start else None,
        'resets_at': resets_at.isoformat() if resets_at else None,
        'total': total,
        'entries': entries,
        'me': me_payload,
    }
