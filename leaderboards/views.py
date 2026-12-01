from rest_framework import permissions
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from .services import VALID_BOARDS, VALID_GAMES, VALID_PERIODS, get_leaderboard


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def leaderboard_view(request):
    """
    Read-only community leaderboard endpoint.

    Eligibility: active, non-test, non-staff, non-superuser player accounts
    with score > 0.
    Privacy: returns only public ranking fields (rank, user_id, username,
    avatar, overall XP tier, score, and winning game/timestamp for wins) —
    never balances, wagers, payouts, or emails.
    """
    board = request.query_params.get('board', 'xp')
    period = request.query_params.get('period', 'all')
    game = request.query_params.get('game') or None

    errors = {}
    if board not in VALID_BOARDS:
        errors['board'] = [f'Invalid board. Must be one of: {", ".join(VALID_BOARDS)}.']
    if period not in VALID_PERIODS:
        errors['period'] = [f'Invalid period. Must be one of: {", ".join(VALID_PERIODS)}.']
    if game is not None and game not in VALID_GAMES:
        errors['game'] = [f'Invalid game. Must be one of: {", ".join(VALID_GAMES)}.']

    if errors:
        raise ValidationError(errors)

    payload = get_leaderboard(
        board=board,
        period=period,
        game=game,
        caller=request.user,
        request=request,
    )
    return Response(payload)
