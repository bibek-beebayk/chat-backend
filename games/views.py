from datetime import timedelta

from django.db.models import Count, F, Max, Q
from django.utils import timezone
from rest_framework import permissions
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from .models import Game
from .serializers import GameSerializer, PaidGameSerializer


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def game_list_view(request):
    games = Game.objects.filter(is_active=True, kind=Game.KIND_IN_APP)
    # Pass request context so ImageField.to_representation resolves
    # `thumbnail` to an absolute URL - required in local dev, where
    # FileSystemStorage returns a bare relative /media/... path (S3Storage
    # in staging/prod already returns an absolute URL either way).
    return Response(GameSerializer(games, many=True, context={'request': request}).data)


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def paid_game_list_view(request):
    games = (
        Game.objects
        .filter(is_active=True, kind=Game.KIND_PAID)
        .order_by('sort_order', 'name')
    )
    return Response(PaidGameSerializer(games, many=True, context={'request': request}).data)


RANGE_DELTAS = {
    'week': timedelta(days=7),
    'month': timedelta(days=30),
}


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def player_stats_view(request):
    """
    Cross-game play stats for the profile page - aggregated live across the
    four round tables (no aggregate counters cached anywhere), each game's
    own real win-signal field. Lazy-imported for the same reason as
    xp.views._has_first_win: avoids a circular import with the low-level
    xp app these game apps already depend on.

    Computes per-game stats once (under the `games` key in plinko/slots/
    rocket/hilo order) and derives the top-level totals and highest
    multiplier from those per-game numbers so they can never drift.
    """
    from hilo.models import HiLoRound
    from plinko.models import PlinkoRound
    from rocket.models import RocketRound
    from slots.models import SlotRound

    range_param = request.query_params.get('range', 'all')
    if range_param not in RANGE_DELTAS:
        range_param = 'all'
    delta = RANGE_DELTAS.get(range_param)
    since = timezone.now() - delta if delta else None

    user = request.user
    plinko_qs = PlinkoRound.objects.filter(user=user)
    slots_qs = SlotRound.objects.filter(user=user)
    rocket_qs = RocketRound.objects.filter(user=user)
    hilo_qs = HiLoRound.objects.filter(user=user)
    if since:
        plinko_qs = plinko_qs.filter(created_at__gte=since)
        slots_qs = slots_qs.filter(created_at__gte=since)
        rocket_qs = rocket_qs.filter(created_at__gte=since)
        hilo_qs = hilo_qs.filter(created_at__gte=since)

    per_game_raw = {
        'plinko': plinko_qs.aggregate(
            rounds_played=Count('id'),
            total_wins=Count('id', filter=Q(payout_amount__gt=F('wager_amount'))),
            highest_multiplier=Max('multiplier'),
        ),
        'slots': slots_qs.aggregate(
            rounds_played=Count('id'),
            total_wins=Count('id', filter=Q(payout_amount__gt=0)),
            highest_multiplier=Max('total_multiplier'),
        ),
        'rocket': rocket_qs.aggregate(
            rounds_played=Count('id'),
            total_wins=Count('id', filter=Q(status=RocketRound.STATUS_CASHED_OUT)),
            highest_multiplier=Max('cashout_multiplier', filter=Q(status=RocketRound.STATUS_CASHED_OUT)),
        ),
        'hilo': hilo_qs.aggregate(
            rounds_played=Count('id'),
            total_wins=Count('id', filter=Q(status=HiLoRound.STATUS_CASHED_OUT)),
            highest_multiplier=Max('multiplier', filter=Q(status=HiLoRound.STATUS_CASHED_OUT)),
        ),
    }

    rounds_played = sum(g['rounds_played'] for g in per_game_raw.values())
    total_wins = sum(g['total_wins'] for g in per_game_raw.values())
    multipliers = [
        g['highest_multiplier']
        for g in per_game_raw.values()
        if g['highest_multiplier'] is not None
    ]
    highest_multiplier = max(multipliers) if multipliers else None

    games = {
        slug: {
            'rounds_played': g['rounds_played'],
            'total_wins': g['total_wins'],
            'highest_multiplier': str(g['highest_multiplier']) if g['highest_multiplier'] is not None else None,
        }
        for slug, g in per_game_raw.items()
    }

    return Response({
        'range': range_param,
        'rounds_played': rounds_played,
        'total_wins': total_wins,
        'highest_multiplier': str(highest_multiplier) if highest_multiplier is not None else None,
        'games': games,
    })


RECENT_WINS_LIMIT = 8


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def recent_wins_view(request, slug):
    """
    Most recent winning rounds for one game, across all real (non-test)
    players - powers the game details page's "Recent Wins" list. Each
    game's round table has its own win-signal and multiplier field, same
    as player_stats_view above; lazy-imported for the same circular-import
    reason. is_test_user=False keeps seeded/QA accounts out of a feed real
    players see.
    """
    from hilo.models import HiLoRound
    from plinko.models import PlinkoRound
    from rocket.models import RocketRound
    from slots.models import SlotRound

    if slug == 'plinko':
        qs = (
            PlinkoRound.objects
            .filter(payout_amount__gt=F('wager_amount'), user__is_test_user=False)
            .select_related('user')
            .order_by('-created_at')[:RECENT_WINS_LIMIT]
        )
        entries = [(r.user, r.multiplier, r.created_at) for r in qs]
    elif slug == 'slots':
        qs = (
            SlotRound.objects
            .filter(payout_amount__gt=0, user__is_test_user=False)
            .select_related('user')
            .order_by('-created_at')[:RECENT_WINS_LIMIT]
        )
        entries = [(r.user, r.total_multiplier, r.created_at) for r in qs]
    elif slug == 'rocket':
        qs = (
            RocketRound.objects
            .filter(status=RocketRound.STATUS_CASHED_OUT, user__is_test_user=False)
            .select_related('user')
            .order_by('-created_at')[:RECENT_WINS_LIMIT]
        )
        entries = [(r.user, r.cashout_multiplier, r.created_at) for r in qs]
    elif slug == 'hilo':
        qs = (
            HiLoRound.objects
            .filter(status=HiLoRound.STATUS_CASHED_OUT, user__is_test_user=False)
            .select_related('user')
            .order_by('-created_at')[:RECENT_WINS_LIMIT]
        )
        entries = [(r.user, r.multiplier, r.created_at) for r in qs]
    else:
        return Response({'error': 'Unknown game.'}, status=404)

    return Response([
        {
            'username': user.username,
            'multiplier': str(multiplier),
            'created_at': created_at,
        }
        for user, multiplier, created_at in entries
    ])
