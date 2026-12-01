from datetime import timedelta
from decimal import Decimal
import json

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from games.models import Game
from hilo.models import HiLoRound
from plinko.models import PlinkoRound
from rocket.models import RocketRound
from slots.models import SlotRound
from xp.models import XPBalance, XPLedgerEntry
from xp.ranks import rank_for_xp

User = get_user_model()


class LeaderboardAPITests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

        self.client = APIClient()
        self.url = reverse('leaderboard-list')

        self.p1 = User.objects.create_user(
            username='alice',
            email='alice@example.com',
            password='password123',
            user_type='player',
        )
        self.p2 = User.objects.create_user(
            username='bob',
            email='bob@example.com',
            password='password123',
            user_type='player',
        )
        self.p3 = User.objects.create_user(
            username='charlie',
            email='charlie@example.com',
            password='password123',
            user_type='player',
        )
        self.unranked = User.objects.create_user(
            username='newbie',
            email='newbie@example.com',
            password='password123',
            user_type='player',
        )

        # Ineligible users
        self.test_user = User.objects.create_user(
            username='qa_tester',
            email='qa@example.com',
            password='password123',
            user_type='player',
            is_test_user=True,
        )
        self.staff_user = User.objects.create_user(
            username='staff_member',
            email='staff@example.com',
            password='password123',
            user_type='player',
            is_staff=True,
        )
        self.inactive_user = User.objects.create_user(
            username='inactive_player',
            email='inactive@example.com',
            password='password123',
            user_type='player',
            is_active=False,
        )
        self.agent_user = User.objects.create_user(
            username='agent_one',
            email='agent@example.com',
            password='password123',
            user_type='agent',
        )

        # Games for round creation
        self.plinko_game, _ = Game.objects.get_or_create(slug='plinko', defaults={'name': 'Plinko'})
        self.slots_game, _ = Game.objects.get_or_create(slug='slots', defaults={'name': 'Rollin 3x3'})
        self.rocket_game, _ = Game.objects.get_or_create(slug='rocket', defaults={'name': 'Rollin Rocket'})
        self.hilo_game, _ = Game.objects.get_or_create(slug='hilo', defaults={'name': 'Rollin Hi-Lo'})

    def _get_data(self, params=None):
        resp = self.client.get(self.url, params or {})
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        return body['data'] if isinstance(body, dict) and 'data' in body else body

    def test_unauthenticated_rejected(self):
        resp = self.client.get(self.url)
        self.assertIn(resp.status_code, (401, 403))

    def test_invalid_params_return_400(self):
        self.client.force_authenticate(user=self.p1)

        r1 = self.client.get(self.url, {'board': 'invalid'})
        self.assertEqual(r1.status_code, 400)

        r2 = self.client.get(self.url, {'period': 'decade'})
        self.assertEqual(r2.status_code, 400)

        r3 = self.client.get(self.url, {'board': 'wins', 'game': 'roulette'})
        self.assertEqual(r3.status_code, 400)

        # Unknown game slug returns 400 even when board != wins
        r4 = self.client.get(self.url, {'board': 'xp', 'game': 'unknown'})
        self.assertEqual(r4.status_code, 400)

    def test_xp_all_time_ordering_tiers_and_exclusions(self):
        XPBalance.objects.create(user=self.p1, total_xp=5000)
        XPBalance.objects.create(user=self.p2, total_xp=1200)
        XPBalance.objects.create(user=self.p3, total_xp=300)
        XPBalance.objects.create(user=self.unranked, total_xp=0)
        # Ineligible users with huge XP should be excluded
        XPBalance.objects.create(user=self.test_user, total_xp=99999)
        XPBalance.objects.create(user=self.staff_user, total_xp=88888)
        XPBalance.objects.create(user=self.inactive_user, total_xp=77777)
        XPBalance.objects.create(user=self.agent_user, total_xp=66666)

        self.client.force_authenticate(user=self.p2)
        data = self._get_data({'board': 'xp', 'period': 'all'})

        self.assertEqual(data['board'], 'xp')
        self.assertEqual(data['period'], 'all')
        self.assertIsNone(data['period_start'])
        self.assertIsNone(data['resets_at'])
        self.assertEqual(data['total'], 3)

        usernames = [e['username'] for e in data['entries']]
        self.assertEqual(usernames, ['alice', 'bob', 'charlie'])

        expected_p1_tier = rank_for_xp(5000)
        self.assertEqual(data['entries'][0]['tier_slug'], expected_p1_tier.slug)
        self.assertEqual(data['entries'][0]['tier_label'], expected_p1_tier.label)
        self.assertEqual(data['entries'][0]['score'], 5000)
        self.assertEqual(data['entries'][0]['rank'], 1)

        # me for rank 2 (bob)
        self.assertEqual(data['me']['rank'], 2)
        self.assertEqual(data['me']['score'], 1200)
        self.assertEqual(data['me']['gap_to_next'], 3800)
        self.assertEqual(data['me']['entry']['username'], 'bob')

        # me for rank 1 (alice) => gap_to_next is None
        self.client.force_authenticate(user=self.p1)
        data_p1 = self._get_data({'board': 'xp', 'period': 'all'})
        self.assertEqual(data_p1['me']['rank'], 1)
        self.assertIsNone(data_p1['me']['gap_to_next'])

        # me for unranked eligible player
        self.client.force_authenticate(user=self.unranked)
        data_unranked = self._get_data({'board': 'xp', 'period': 'all'})
        self.assertIsNone(data_unranked['me']['rank'])
        self.assertIsNone(data_unranked['me']['entry'])
        self.assertIsNone(data_unranked['me']['gap_to_next'])

        # me for ineligible caller (staff) => me is None
        self.client.force_authenticate(user=self.staff_user)
        data_staff = self._get_data({'board': 'xp', 'period': 'all'})
        self.assertIsNone(data_staff['me'])

    def test_xp_week_window_sums_only_earn_entries_in_window(self):
        now = timezone.now()
        local_midnight = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = local_midnight - timedelta(days=local_midnight.weekday())

        XPBalance.objects.create(user=self.p1, total_xp=4000)
        XPBalance.objects.create(user=self.p2, total_xp=500)

        # p1: 100 earn inside week, +500 adjustment inside week (ignored), +900 earn last week (ignored)
        e_in = XPLedgerEntry.objects.create(
            user=self.p1, entry_type=XPLedgerEntry.ENTRY_EARN, delta=100, xp_after=4000,
        )
        XPLedgerEntry.objects.filter(pk=e_in.pk).update(created_at=week_start + timedelta(minutes=10))

        e_adj = XPLedgerEntry.objects.create(
            user=self.p1, entry_type=XPLedgerEntry.ENTRY_ADJUSTMENT, delta=500, xp_after=4000,
        )
        XPLedgerEntry.objects.filter(pk=e_adj.pk).update(created_at=week_start + timedelta(minutes=20))

        e_old = XPLedgerEntry.objects.create(
            user=self.p1, entry_type=XPLedgerEntry.ENTRY_EARN, delta=900, xp_after=3000,
        )
        XPLedgerEntry.objects.filter(pk=e_old.pk).update(created_at=week_start - timedelta(hours=2))

        # p2: 250 earn inside week
        e_p2 = XPLedgerEntry.objects.create(
            user=self.p2, entry_type=XPLedgerEntry.ENTRY_EARN, delta=250, xp_after=500,
        )
        XPLedgerEntry.objects.filter(pk=e_p2.pk).update(created_at=week_start + timedelta(minutes=30))

        self.client.force_authenticate(user=self.p1)
        data = self._get_data({'board': 'xp', 'period': 'week'})

        self.assertIsNotNone(data['period_start'])
        self.assertIsNotNone(data['resets_at'])
        self.assertEqual([e['username'] for e in data['entries']], ['bob', 'alice'])
        self.assertEqual(data['entries'][0]['score'], 250)
        self.assertEqual(data['entries'][1]['score'], 100)
        # Tier still comes from overall XPBalance.total_xp (4000 for alice)
        self.assertEqual(data['entries'][1]['tier_slug'], rank_for_xp(4000).slug)

    def test_wins_board_rules_single_row_per_player_and_game_filter(self):
        now = timezone.now()

        # p1: losing plinko (payout <= wager) ignored, winning plinko 5.00x, winning slots 12.50x
        PlinkoRound.objects.create(
            user=self.p1, game=self.plinko_game, rows=8, risk_level='low',
            wager_amount=10, slot_index=4, multiplier=Decimal('0.50'),
            payout_amount=Decimal('5.00'), path=[], balance_after=Decimal('95.00'),
        )
        PlinkoRound.objects.create(
            user=self.p1, game=self.plinko_game, rows=8, risk_level='high',
            wager_amount=10, slot_index=0, multiplier=Decimal('5.00'),
            payout_amount=Decimal('50.00'), path=[], balance_after=Decimal('145.00'),
        )
        SlotRound.objects.create(
            user=self.p1, game=self.slots_game, wager_amount=10,
            reel_1_stop=0, reel_2_stop=0, reel_3_stop=0, grid_snapshot=[],
            total_multiplier=Decimal('12.50'), payout_amount=Decimal('125.00'),
            balance_before=Decimal('100.00'), balance_after=Decimal('215.00'),
        )

        # p2: crashed rocket (ignored), cashed_out rocket 12.50x achieved EARLIER than p1's slots win
        RocketRound.objects.create(
            user=self.p2, game=self.rocket_game, wager_amount=Decimal('10.00'),
            crash_point=Decimal('25.00'), started_at=now,
            status=RocketRound.STATUS_CRASHED, cashout_multiplier=None, payout_amount=Decimal('0.00'),
        )
        r_win = RocketRound.objects.create(
            user=self.p2, game=self.rocket_game, wager_amount=Decimal('10.00'),
            crash_point=Decimal('20.00'), started_at=now,
            status=RocketRound.STATUS_CASHED_OUT, cashout_multiplier=Decimal('12.50'),
            payout_amount=Decimal('125.00'),
        )
        RocketRound.objects.filter(pk=r_win.pk).update(created_at=now - timedelta(minutes=10))

        # p3: busted hilo (ignored), cashed_out hilo 3.40x
        HiLoRound.objects.create(
            user=self.p3, game=self.hilo_game, wager_amount=Decimal('10.00'),
            current_rank='7', current_suit='hearts', multiplier=Decimal('9.00'),
            status=HiLoRound.STATUS_BUSTED,
        )
        HiLoRound.objects.create(
            user=self.p3, game=self.hilo_game, wager_amount=Decimal('10.00'),
            current_rank='K', current_suit='spades', multiplier=Decimal('3.40'),
            status=HiLoRound.STATUS_CASHED_OUT, payout_amount=Decimal('34.00'),
        )

        self.client.force_authenticate(user=self.p1)
        data = self._get_data({'board': 'wins', 'period': 'all'})

        # Tie at 12.50x broken by earliest achieved_at => bob (#1) ahead of alice (#2), charlie (#3)
        self.assertEqual([e['username'] for e in data['entries']], ['bob', 'alice', 'charlie'])
        self.assertEqual(data['entries'][0]['score'], '12.50')
        self.assertEqual(data['entries'][0]['game'], 'rocket')
        self.assertEqual(data['entries'][1]['score'], '12.50')
        self.assertEqual(data['entries'][1]['game'], 'slots')
        self.assertEqual(data['entries'][2]['score'], '3.40')
        self.assertEqual(data['entries'][2]['game'], 'hilo')

        # Filter by game=plinko => only alice
        cache.clear()
        plinko_data = self._get_data({'board': 'wins', 'period': 'all', 'game': 'plinko'})
        self.assertEqual(plinko_data['game'], 'plinko')
        self.assertEqual([e['username'] for e in plinko_data['entries']], ['alice'])
        self.assertEqual(plinko_data['entries'][0]['score'], '5.00')

    def test_activity_counts_completed_rounds_only(self):
        now = timezone.now()

        # p1: 1 plinko + 1 slots + 1 active rocket (excluded) + 1 active hilo (excluded) => 2
        PlinkoRound.objects.create(
            user=self.p1, game=self.plinko_game, rows=8, risk_level='low',
            wager_amount=10, slot_index=4, multiplier=Decimal('1.00'),
            payout_amount=Decimal('10.00'), path=[], balance_after=Decimal('100.00'),
        )
        SlotRound.objects.create(
            user=self.p1, game=self.slots_game, wager_amount=10,
            reel_1_stop=0, reel_2_stop=0, reel_3_stop=0, grid_snapshot=[],
            total_multiplier=Decimal('0.00'), payout_amount=Decimal('0.00'),
            balance_before=Decimal('100.00'), balance_after=Decimal('90.00'),
        )
        RocketRound.objects.create(
            user=self.p1, game=self.rocket_game, wager_amount=Decimal('10.00'),
            crash_point=Decimal('2.00'), started_at=now,
            status=RocketRound.STATUS_ACTIVE,
        )
        HiLoRound.objects.create(
            user=self.p1, game=self.hilo_game, wager_amount=Decimal('10.00'),
            current_rank='7', current_suit='hearts', multiplier=Decimal('1.00'),
            status=HiLoRound.STATUS_ACTIVE,
        )

        # p2: 1 crashed rocket + 1 cashed_out rocket + 1 busted hilo => 3
        RocketRound.objects.create(
            user=self.p2, game=self.rocket_game, wager_amount=Decimal('10.00'),
            crash_point=Decimal('1.50'), started_at=now,
            status=RocketRound.STATUS_CRASHED,
        )
        RocketRound.objects.create(
            user=self.p2, game=self.rocket_game, wager_amount=Decimal('10.00'),
            crash_point=Decimal('3.00'), started_at=now,
            status=RocketRound.STATUS_CASHED_OUT, cashout_multiplier=Decimal('2.00'),
        )
        HiLoRound.objects.create(
            user=self.p2, game=self.hilo_game, wager_amount=Decimal('10.00'),
            current_rank='8', current_suit='clubs', multiplier=Decimal('1.00'),
            status=HiLoRound.STATUS_BUSTED,
        )

        self.client.force_authenticate(user=self.p1)
        data = self._get_data({'board': 'activity', 'period': 'all'})

        self.assertEqual([e['username'] for e in data['entries']], ['bob', 'alice'])
        self.assertEqual(data['entries'][0]['score'], 3)
        self.assertEqual(data['entries'][1]['score'], 2)

    def test_privacy_no_sensitive_fields_exposed(self):
        XPBalance.objects.create(user=self.p1, total_xp=1000)
        self.client.force_authenticate(user=self.p1)
        resp = self.client.get(self.url, {'board': 'xp', 'period': 'all'})
        self.assertEqual(resp.status_code, 200)
        raw_json = json.dumps(resp.json()).lower()

        for forbidden in ('balance', 'wager', 'payout', 'email'):
            self.assertNotIn(forbidden, raw_json)
