from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from points.models import PointsRedemptionRequest
from xp.models import XPBalance, XPLedgerEntry
from .models import LoginStreakEntry, StreakRedemptionRequest
from .services import clear_streak_after_redemption, record_daily_visit


class LoginStreakRedemptionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='streak-player',
            email='streak-player@example.com',
            password='test-pass-123',
            user_type='player',
        )

    def _record_visit_on(self, visit_date):
        with patch('rewards.services.timezone.localdate', return_value=visit_date):
            return record_daily_visit(self.user)

    def test_completed_redemption_starts_a_fresh_streak_window(self):
        first_day = date(2026, 6, 1)
        for offset in range(7):
            streak = self._record_visit_on(first_day + timedelta(days=offset))

        self.assertEqual(streak.current_streak, 7)
        self.assertEqual(streak.receivable_bonus, Decimal('5.00'))
        self.assertEqual(LoginStreakEntry.objects.filter(user=self.user).count(), 7)

        StreakRedemptionRequest.objects.create(
            user=self.user,
            amount=Decimal('5.00'),
            hi_rollin_username='hi-rollin-player',
            status=StreakRedemptionRequest.STATUS_COMPLETED,
            completed_at=timezone.make_aware(datetime(2026, 6, 7, 12, 0)),
        )
        clear_streak_after_redemption(self.user)

        same_day_streak = self._record_visit_on(date(2026, 6, 7))
        self.assertEqual(same_day_streak.current_streak, 0)
        self.assertEqual(same_day_streak.receivable_bonus, Decimal('0.00'))

        next_day_streak = self._record_visit_on(date(2026, 6, 8))
        self.assertEqual(next_day_streak.current_streak, 1)
        self.assertEqual(next_day_streak.receivable_bonus, Decimal('0.00'))
        self.assertEqual(LoginStreakEntry.objects.filter(user=self.user).count(), 8)


class Streak7DayXPHookTests(TestCase):
    """
    Relies on the seeded 'streak_7day' XPAction (xp/migrations/0002_seed_xp_actions.py).
    XP-only - this is separate from the Hi-Rollin-paid-out receivable_bonus
    covered by LoginStreakRedemptionTests above.
    """

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='streak-xp-player',
            email='streak-xp-player@example.com',
            password='test-pass-123',
            user_type='player',
        )

    def _record_visit_on(self, visit_date):
        with patch('rewards.services.timezone.localdate', return_value=visit_date):
            return record_daily_visit(self.user)

    def test_xp_awarded_exactly_once_on_reaching_day_7(self):
        first_day = date(2026, 7, 1)
        for offset in range(6):
            self._record_visit_on(first_day + timedelta(days=offset))
        self.assertEqual(XPLedgerEntry.objects.filter(user=self.user, action__slug='streak_7day').count(), 0)

        self._record_visit_on(first_day + timedelta(days=6))  # day 7
        self.assertEqual(XPLedgerEntry.objects.filter(user=self.user, action__slug='streak_7day').count(), 1)
        self.assertEqual(XPBalance.objects.get(user=self.user).total_xp, 30)

    def test_xp_does_not_re_fire_on_day_8_within_the_same_cycle(self):
        first_day = date(2026, 7, 1)
        for offset in range(8):
            self._record_visit_on(first_day + timedelta(days=offset))
        self.assertEqual(XPLedgerEntry.objects.filter(user=self.user, action__slug='streak_7day').count(), 1)


class StaffRequestsUnifiedViewTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.staff = User.objects.create_user(
            username='staff_req',
            email='staff_req@example.com',
            password='Password123!',
            user_type='staff',
        )
        self.player_a = User.objects.create_user(
            username='alice_gamer',
            email='alice@example.com',
            password='Password123!',
            user_type='player',
        )
        self.player_b = User.objects.create_user(
            username='bob_winner',
            email='bob@example.com',
            password='Password123!',
            user_type='player',
        )

        now = timezone.now()
        self.streak_old = StreakRedemptionRequest.objects.create(
            user=self.player_a,
            source=StreakRedemptionRequest.SOURCE_LOGIN_STREAK,
            amount=Decimal('5.00'),
            hi_rollin_username='hr_alice_99',
            status=StreakRedemptionRequest.STATUS_PENDING,
        )
        StreakRedemptionRequest.objects.filter(pk=self.streak_old.pk).update(created_at=now - timedelta(hours=30))

        self.points_mid = PointsRedemptionRequest.objects.create(
            user=self.player_b,
            points_amount=1000,
            hi_rollin_credit_amount=Decimal('10.00'),
            status=PointsRedemptionRequest.STATUS_PENDING,
        )
        PointsRedemptionRequest.objects.filter(pk=self.points_mid.pk).update(created_at=now - timedelta(hours=12))

        self.scratch_approved = StreakRedemptionRequest.objects.create(
            user=self.player_b,
            source=StreakRedemptionRequest.SOURCE_SCRATCH_BONUS,
            amount=Decimal('15.00'),
            hi_rollin_username='hr_bob_77',
            status=StreakRedemptionRequest.STATUS_APPROVED,
        )
        StreakRedemptionRequest.objects.filter(pk=self.scratch_approved.pk).update(created_at=now - timedelta(hours=4))

        self.points_no_usd = PointsRedemptionRequest.objects.create(
            user=self.player_a,
            points_amount=500,
            hi_rollin_credit_amount=None,
            status=PointsRedemptionRequest.STATUS_COMPLETED,
            completed_at=now - timedelta(minutes=10),
        )

        self.win_rejected = StreakRedemptionRequest.objects.create(
            user=self.player_a,
            source=StreakRedemptionRequest.SOURCE_WIN_BONUS,
            amount=Decimal('20.00'),
            hi_rollin_username='hr_alice_99',
            status=StreakRedemptionRequest.STATUS_REJECTED,
            staff_note='Duplicate request',
            reviewed_by=self.staff,
            reviewed_at=now - timedelta(minutes=5),
        )

    def test_requires_authentication_and_staff_role(self):
        unauth = self.client.get('/api/rewards/requests/')
        self.assertEqual(unauth.status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.player_a)
        forbidden = self.client.get('/api/rewards/requests/')
        self.assertEqual(forbidden.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn('error', forbidden.data)

    def test_default_needs_action_merges_and_orders_oldest_first_with_counts(self):
        self.client.force_authenticate(user=self.staff)
        res = self.client.get('/api/rewards/requests/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        self.assertEqual(res.data['count'], 3)
        self.assertIsNone(res.data['next_offset'])
        keys = [item['key'] for item in res.data['results']]
        self.assertEqual(
            keys,
            [
                f'streak-{self.streak_old.id}',
                f'points-{self.points_mid.id}',
                f'streak-{self.scratch_approved.id}',
            ],
        )

        counts = res.data['counts']
        self.assertEqual(counts['pending'], 2)
        self.assertEqual(counts['approved'], 1)
        self.assertEqual(counts['completed_today'], 1)
        self.assertEqual(counts['rejected_today'], 1)
        self.assertEqual(counts['by_source'], {
            'login_streak': 1,
            'scratch_bonus': 1,
            'win_bonus': 0,
            'points': 1,
        })
        self.assertEqual(counts['amount_awaiting'], '30.00')
        self.assertIsNotNone(res.data['oldest_needs_action_at'])

    def test_source_filter_search_and_pagination(self):
        self.client.force_authenticate(user=self.staff)

        # Source filter
        pts_res = self.client.get('/api/rewards/requests/?source=points')
        self.assertEqual(pts_res.status_code, status.HTTP_200_OK)
        self.assertEqual(pts_res.data['count'], 1)
        self.assertEqual(pts_res.data['results'][0]['kind'], 'points')
        self.assertEqual(pts_res.data['results'][0]['amount'], '10.00')
        self.assertEqual(pts_res.data['results'][0]['unit'], 'usd')

        # Completed points without hi_rollin_credit_amount falls back to pts unit
        comp_pts = self.client.get('/api/rewards/requests/?status=completed&source=points')
        self.assertEqual(comp_pts.status_code, status.HTTP_200_OK)
        self.assertEqual(comp_pts.data['results'][0]['unit'], 'pts')
        self.assertEqual(comp_pts.data['results'][0]['amount'], '500.00')

        # Search by username, email, and hi_rollin_username
        by_user = self.client.get('/api/rewards/requests/?search=ALICE_GAMER')
        self.assertEqual(by_user.data['count'], 1)
        self.assertEqual(by_user.data['results'][0]['key'], f'streak-{self.streak_old.id}')

        by_email = self.client.get('/api/rewards/requests/?search=bob@example.com')
        self.assertEqual(by_email.data['count'], 2)

        by_hr = self.client.get('/api/rewards/requests/?search=hr_bob_77')
        self.assertEqual(by_hr.data['count'], 1)
        self.assertEqual(by_hr.data['results'][0]['key'], f'streak-{self.scratch_approved.id}')

        # Pagination + newest ordering
        page1 = self.client.get('/api/rewards/requests/?ordering=newest&limit=2&offset=0')
        self.assertEqual(page1.data['count'], 3)
        self.assertEqual(page1.data['next_offset'], 2)
        self.assertEqual(len(page1.data['results']), 2)
        self.assertEqual(page1.data['results'][0]['key'], f'streak-{self.scratch_approved.id}')

        page2 = self.client.get('/api/rewards/requests/?ordering=newest&limit=2&offset=2')
        self.assertEqual(page2.data['count'], 3)
        self.assertIsNone(page2.data['next_offset'])
        self.assertEqual(len(page2.data['results']), 1)
        self.assertEqual(page2.data['results'][0]['key'], f'streak-{self.streak_old.id}')
