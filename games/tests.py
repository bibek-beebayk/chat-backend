from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .models import Game


class GameListViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='games-player',
            email='games-player@example.com',
            password='test-pass-123',
            user_type='player',
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_only_active_games_are_listed(self):
        Game.objects.create(name='Active Game', slug='active-game', is_active=True)
        Game.objects.create(name='Inactive Game', slug='inactive-game', is_active=False)

        response = self.client.get(reverse('games-list'))

        self.assertEqual(response.status_code, 200)
        slugs = [item['slug'] for item in response.data]
        self.assertIn('active-game', slugs)
        self.assertNotIn('inactive-game', slugs)

    def test_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.get(reverse('games-list'))
        self.assertEqual(response.status_code, 401)


from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from hilo.models import HiLoRound
from plinko.models import PlinkoRound
from rocket.models import RocketRound
from slots.models import SlotRound


def _make_plinko_round(user, game, *, wager_amount=10, multiplier=Decimal('2.00'), created_at=None):
    payout = Decimal(wager_amount) * multiplier
    round_obj = PlinkoRound.objects.create(
        user=user,
        game=game,
        rows=8,
        risk_level='medium',
        wager_amount=wager_amount,
        slot_index=4,
        multiplier=multiplier,
        payout_amount=payout,
        path=[0, 1, 0, 1, 0, 1, 0, 1],
        balance_after=Decimal('1000.00'),
    )
    if created_at:
        PlinkoRound.objects.filter(id=round_obj.id).update(created_at=created_at)
    return round_obj


def _make_slot_round(user, game, *, wager_amount=10, payout_amount=Decimal('0.00'), created_at=None):
    round_obj = SlotRound.objects.create(
        user=user,
        game=game,
        wager_amount=wager_amount,
        reel_1_stop=0,
        reel_2_stop=0,
        reel_3_stop=0,
        grid_snapshot=[[1, 1, 1], [1, 1, 1], [1, 1, 1]],
        total_multiplier=(payout_amount / wager_amount) if payout_amount else Decimal('0.00'),
        payout_amount=payout_amount,
        net_result=payout_amount - wager_amount,
        balance_before=Decimal('1000.00'),
        balance_after=Decimal('1000.00'),
    )
    if created_at:
        SlotRound.objects.filter(id=round_obj.id).update(created_at=created_at)
    return round_obj


def _make_rocket_round(user, game, *, wager_amount=Decimal('10.00'), status=RocketRound.STATUS_CRASHED,
                        cashout_multiplier=None, created_at=None):
    round_obj = RocketRound.objects.create(
        user=user,
        game=game,
        wager_amount=wager_amount,
        crash_point=Decimal('2.50'),
        started_at=timezone.now(),
        status=status,
        cashout_multiplier=cashout_multiplier,
        payout_amount=(wager_amount * cashout_multiplier) if cashout_multiplier else Decimal('0.00'),
    )
    if created_at:
        RocketRound.objects.filter(id=round_obj.id).update(created_at=created_at)
    return round_obj


def _make_hilo_round(user, game, *, wager_amount=Decimal('10.00'), status=HiLoRound.STATUS_BUSTED,
                      multiplier=Decimal('1.00'), created_at=None):
    round_obj = HiLoRound.objects.create(
        user=user,
        game=game,
        wager_amount=wager_amount,
        current_rank='7',
        current_suit='hearts',
        multiplier=multiplier,
        status=status,
        payout_amount=(wager_amount * multiplier) if status == HiLoRound.STATUS_CASHED_OUT else Decimal('0.00'),
    )
    if created_at:
        HiLoRound.objects.filter(id=round_obj.id).update(created_at=created_at)
    return round_obj


class PlayerStatsViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='stats-player',
            email='stats-player@example.com',
            password='test-pass-123',
            user_type='player',
        )
        # These slugs are already seeded via migrations (plinko/slots/rocket
        # apps each seed their own Game row) - fetch rather than create to
        # avoid colliding with the seeded rows in every test database.
        self.plinko_game, _ = Game.objects.get_or_create(slug='plinko', defaults={'name': 'Plinko'})
        self.slots_game, _ = Game.objects.get_or_create(slug='slots', defaults={'name': 'Rollin 3x3'})
        self.rocket_game, _ = Game.objects.get_or_create(slug='rocket', defaults={'name': 'Rollin Rocket'})
        self.hilo_game, _ = Game.objects.get_or_create(slug='hilo', defaults={'name': 'Rollin Hi-Lo'})
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_aggregates_rounds_wins_and_highest_multiplier_across_games(self):
        _make_plinko_round(self.user, self.plinko_game, wager_amount=10, multiplier=Decimal('3.00'))  # win
        _make_plinko_round(self.user, self.plinko_game, wager_amount=10, multiplier=Decimal('0.50'))  # loss
        _make_slot_round(self.user, self.slots_game, wager_amount=10, payout_amount=Decimal('0.00'))  # loss
        _make_rocket_round(self.user, self.rocket_game, status=RocketRound.STATUS_CASHED_OUT, cashout_multiplier=Decimal('12.00'))  # win

        response = self.client.get(reverse('games-player-stats'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['rounds_played'], 4)
        self.assertEqual(response.data['total_wins'], 2)
        self.assertEqual(Decimal(response.data['highest_multiplier']), Decimal('12.00'))

        games = response.data['games']
        self.assertEqual(list(games.keys()), ['plinko', 'slots', 'rocket', 'hilo'])
        self.assertEqual(games['plinko']['rounds_played'], 2)
        self.assertEqual(games['plinko']['total_wins'], 1)
        self.assertEqual(Decimal(games['plinko']['highest_multiplier']), Decimal('3.00'))
        self.assertEqual(games['slots']['rounds_played'], 1)
        self.assertEqual(games['slots']['total_wins'], 0)
        self.assertEqual(games['rocket']['rounds_played'], 1)
        self.assertEqual(games['rocket']['total_wins'], 1)
        self.assertEqual(Decimal(games['rocket']['highest_multiplier']), Decimal('12.00'))
        self.assertEqual(games['hilo'], {'rounds_played': 0, 'total_wins': 0, 'highest_multiplier': None})

        self.assertEqual(response.data['rounds_played'], sum(g['rounds_played'] for g in games.values()))
        self.assertEqual(response.data['total_wins'], sum(g['total_wins'] for g in games.values()))

    def test_per_game_breakdown_with_hilo_and_range_filter(self):
        old = timezone.now() - timedelta(days=30)
        _make_hilo_round(self.user, self.hilo_game, status=HiLoRound.STATUS_CASHED_OUT, multiplier=Decimal('8.50'), created_at=old)
        _make_hilo_round(self.user, self.hilo_game, status=HiLoRound.STATUS_CASHED_OUT, multiplier=Decimal('2.40'))
        _make_hilo_round(self.user, self.hilo_game, status=HiLoRound.STATUS_BUSTED, multiplier=Decimal('9.99'))
        _make_slot_round(self.user, self.slots_game, wager_amount=10, payout_amount=Decimal('50.00'))

        week_resp = self.client.get(reverse('games-player-stats'), {'range': 'week'})
        self.assertEqual(week_resp.status_code, 200)
        games = week_resp.data['games']
        self.assertEqual(games['hilo']['rounds_played'], 2)
        self.assertEqual(games['hilo']['total_wins'], 1)
        self.assertEqual(Decimal(games['hilo']['highest_multiplier']), Decimal('2.40'))
        self.assertEqual(games['slots']['rounds_played'], 1)
        self.assertEqual(games['slots']['total_wins'], 1)
        self.assertEqual(Decimal(games['slots']['highest_multiplier']), Decimal('5.00'))
        self.assertEqual(week_resp.data['rounds_played'], 3)
        self.assertEqual(week_resp.data['total_wins'], 2)
        self.assertEqual(Decimal(week_resp.data['highest_multiplier']), Decimal('5.00'))

    def test_week_range_excludes_older_rounds(self):
        old = timezone.now() - timedelta(days=30)
        _make_plinko_round(self.user, self.plinko_game, wager_amount=10, multiplier=Decimal('5.00'), created_at=old)
        _make_plinko_round(self.user, self.plinko_game, wager_amount=10, multiplier=Decimal('2.00'))

        response = self.client.get(reverse('games-player-stats'), {'range': 'week'})
        self.assertEqual(response.data['rounds_played'], 1)
        self.assertEqual(Decimal(response.data['highest_multiplier']), Decimal('2.00'))
        self.assertEqual(response.data['games']['plinko']['rounds_played'], 1)
        self.assertEqual(Decimal(response.data['games']['plinko']['highest_multiplier']), Decimal('2.00'))

    def test_no_rounds_returns_null_highest_multiplier(self):
        response = self.client.get(reverse('games-player-stats'))
        self.assertEqual(response.data['rounds_played'], 0)
        self.assertEqual(response.data['total_wins'], 0)
        self.assertIsNone(response.data['highest_multiplier'])
        self.assertEqual(
            response.data['games'],
            {
                'plinko': {'rounds_played': 0, 'total_wins': 0, 'highest_multiplier': None},
                'slots': {'rounds_played': 0, 'total_wins': 0, 'highest_multiplier': None},
                'rocket': {'rounds_played': 0, 'total_wins': 0, 'highest_multiplier': None},
                'hilo': {'rounds_played': 0, 'total_wins': 0, 'highest_multiplier': None},
            },
        )

    def test_invalid_range_falls_back_to_all(self):
        response = self.client.get(reverse('games-player-stats'), {'range': 'bogus'})
        self.assertEqual(response.data['range'], 'all')

    def test_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.get(reverse('games-player-stats'))
        self.assertEqual(response.status_code, 401)


class RecentWinsViewTests(TestCase):
    def setUp(self):
        self.viewer = get_user_model().objects.create_user(
            username='recent-wins-viewer',
            email='recent-wins-viewer@example.com',
            password='test-pass-123',
            user_type='player',
        )
        self.winner = get_user_model().objects.create_user(
            username='recent-wins-winner',
            email='recent-wins-winner@example.com',
            password='test-pass-123',
            user_type='player',
        )
        self.test_winner = get_user_model().objects.create_user(
            username='recent-wins-test-account',
            email='recent-wins-test-account@example.com',
            password='test-pass-123',
            user_type='player',
            is_test_user=True,
        )
        self.plinko_game, _ = Game.objects.get_or_create(slug='plinko', defaults={'name': 'Plinko'})
        self.client = APIClient()
        self.client.force_authenticate(user=self.viewer)

    def test_returns_only_wins_ordered_by_recency(self):
        older = timezone.now() - timedelta(hours=1)
        _make_plinko_round(self.winner, self.plinko_game, wager_amount=10, multiplier=Decimal('0.50'))  # loss - excluded
        win1 = _make_plinko_round(self.winner, self.plinko_game, wager_amount=10, multiplier=Decimal('3.00'), created_at=older)
        win2 = _make_plinko_round(self.winner, self.plinko_game, wager_amount=10, multiplier=Decimal('5.00'))

        response = self.client.get(reverse('games-recent-wins', args=['plinko']))
        self.assertEqual(response.status_code, 200)
        usernames = [entry['username'] for entry in response.data]
        self.assertEqual(usernames, ['recent-wins-winner', 'recent-wins-winner'])
        self.assertEqual(Decimal(response.data[0]['multiplier']), Decimal('5.00'))
        self.assertEqual(Decimal(response.data[1]['multiplier']), Decimal('3.00'))

    def test_excludes_test_accounts(self):
        _make_plinko_round(self.test_winner, self.plinko_game, wager_amount=10, multiplier=Decimal('9.00'))
        response = self.client.get(reverse('games-recent-wins', args=['plinko']))
        self.assertEqual(response.data, [])

    def test_unknown_game_returns_404(self):
        response = self.client.get(reverse('games-recent-wins', args=['not-a-game']))
        self.assertEqual(response.status_code, 404)

    def test_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.get(reverse('games-recent-wins', args=['plinko']))
        self.assertEqual(response.status_code, 401)


class PaidGameListViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='paid-games-player',
            email='paid-games-player@example.com',
            password='test-pass-123',
            user_type='player',
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def test_in_app_list_excludes_paid_games(self):
        Game.objects.create(
            name='In-App Only',
            slug='in-app-only',
            kind=Game.KIND_IN_APP,
            is_active=True,
        )
        Game.objects.create(
            name='Partner App',
            slug='partner-app',
            kind=Game.KIND_PAID,
            download_url='https://example.com/partner',
            is_active=True,
        )

        response = self.client.get(reverse('games-list'))
        self.assertEqual(response.status_code, 200)
        slugs = [item['slug'] for item in response.data]
        self.assertIn('in-app-only', slugs)
        self.assertNotIn('partner-app', slugs)
        # Existing slug lookup for in_app games still works
        self.assertTrue(Game.objects.filter(slug='plinko', kind=Game.KIND_IN_APP).exists())

    def test_paid_list_returns_active_paid_games_ordered_by_sort_order_then_name(self):
        Game.objects.create(
            name='Zeta Partner',
            slug='zeta-partner',
            kind=Game.KIND_PAID,
            download_url='https://example.com/zeta',
            sort_order=2,
            is_active=True,
        )
        Game.objects.create(
            name='Beta Partner',
            slug='beta-partner',
            kind=Game.KIND_PAID,
            download_url='https://example.com/beta',
            sort_order=1,
            is_active=True,
        )
        Game.objects.create(
            name='Alpha Partner',
            slug='alpha-partner',
            kind=Game.KIND_PAID,
            download_url='',
            sort_order=1,
            is_active=True,
        )
        Game.objects.create(
            name='Hidden Partner',
            slug='hidden-partner',
            kind=Game.KIND_PAID,
            download_url='https://example.com/hidden',
            sort_order=0,
            is_active=False,
        )
        Game.objects.create(
            name='Regular In-App',
            slug='regular-in-app',
            kind=Game.KIND_IN_APP,
            is_active=True,
        )

        response = self.client.get(reverse('games-paid-list'))
        self.assertEqual(response.status_code, 200)
        slugs = [item['slug'] for item in response.data]
        self.assertEqual(slugs, ['alpha-partner', 'beta-partner', 'zeta-partner'])
        self.assertEqual(response.data[1]['download_url'], 'https://example.com/beta')
        self.assertEqual(response.data[0]['download_url'], '')

    def test_paid_list_requires_authentication(self):
        self.client.force_authenticate(user=None)
        response = self.client.get(reverse('games-paid-list'))
        self.assertEqual(response.status_code, 401)
