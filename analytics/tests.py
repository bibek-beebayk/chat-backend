from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from analytics.models import ActivityEvent
from chat.models import Message, Room
from points.models import PointsRedemptionRequest
from rewards.models import StreakRedemptionRequest

User = get_user_model()

STAFF_ONLY_KEYS = (
    'new_members_7d',
    'new_members_7d_total',
    'pending_points_redemptions',
    'unanswered_support_rooms',
    'oldest_unanswered_support_at',
    'oldest_pending_redemption_at',
)


class HomeStatsAndActivityViewTests(APITestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='staff_dash',
            email='staff_dash@example.com',
            password='Password123!',
            user_type='staff',
        )
        self.player = User.objects.create_user(
            username='player_dash',
            email='player_dash@example.com',
            password='Password123!',
            user_type='player',
        )
        self.player_two = User.objects.create_user(
            username='player_dash_2',
            email='player_dash_2@example.com',
            password='Password123!',
            user_type='player',
        )

    def test_home_stats_omits_staff_fields_for_players(self):
        self.client.force_authenticate(user=self.player)
        response = self.client.get('/api/analytics/home-stats/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        for key in ('active_members', 'online_now', 'redeemable_bonuses', 'active_events'):
            self.assertIn(key, response.data)
        for key in STAFF_ONLY_KEYS:
            self.assertNotIn(key, response.data)

    def test_home_stats_includes_staff_fields_for_staff(self):
        now = timezone.now()
        # Move player_two's signup 3 days back so we cover multiple buckets in 7d series.
        User.objects.filter(pk=self.player_two.pk).update(date_joined=now - timedelta(days=3))

        # Pending and approved streak redemptions
        older_redemption = StreakRedemptionRequest.objects.create(
            user=self.player,
            source=StreakRedemptionRequest.SOURCE_LOGIN_STREAK,
            amount=Decimal('25.00'),
            status=StreakRedemptionRequest.STATUS_PENDING,
        )
        older_ts = now - timedelta(hours=30)
        StreakRedemptionRequest.objects.filter(pk=older_redemption.pk).update(created_at=older_ts)
        StreakRedemptionRequest.objects.create(
            user=self.player_two,
            source=StreakRedemptionRequest.SOURCE_WIN_BONUS,
            amount=Decimal('10.00'),
            status=StreakRedemptionRequest.STATUS_PENDING,
        )
        StreakRedemptionRequest.objects.create(
            user=self.player,
            source=StreakRedemptionRequest.SOURCE_SCRATCH_BONUS,
            amount=Decimal('5.00'),
            status=StreakRedemptionRequest.STATUS_APPROVED,
        )

        # Pending and completed points redemptions
        PointsRedemptionRequest.objects.create(
            user=self.player,
            points_amount=500,
            hi_rollin_credit_amount=Decimal('5.00'),
            status=PointsRedemptionRequest.STATUS_PENDING,
        )
        PointsRedemptionRequest.objects.create(
            user=self.player_two,
            points_amount=500,
            hi_rollin_credit_amount=Decimal('5.00'),
            status=PointsRedemptionRequest.STATUS_COMPLETED,
        )

        # Support room 1: open, latest message from player -> unanswered
        open_unanswered = Room.objects.create(
            name='Support Unanswered',
            room_type='support',
            status='OPEN',
        )
        unanswered_msg = Message.objects.create(
            room=open_unanswered,
            sender=self.player,
            content='Need help!',
        )
        unanswered_ts = now - timedelta(hours=5)
        Message.objects.filter(pk=unanswered_msg.pk).update(timestamp=unanswered_ts)

        # Support room 2: open, latest message from staff -> answered (should NOT count)
        open_answered = Room.objects.create(
            name='Support Answered',
            room_type='support',
            status='OPEN',
        )
        Message.objects.create(room=open_answered, sender=self.player_two, content='Hello?')
        Message.objects.create(room=open_answered, sender=self.staff, content='On it!')

        # Support room 3: closed, latest message from player -> closed (should NOT count)
        closed_room = Room.objects.create(
            name='Support Closed',
            room_type='support',
            status='CLOSED',
        )
        Message.objects.create(room=closed_room, sender=self.player, content='Old issue')

        self.client.force_authenticate(user=self.staff)
        response = self.client.get('/api/analytics/home-stats/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        for key in ('active_members', 'online_now', 'redeemable_bonuses', 'active_events'):
            self.assertIn(key, response.data)
        for key in STAFF_ONLY_KEYS:
            self.assertIn(key, response.data)

        self.assertEqual(len(response.data['new_members_7d']), 7)
        self.assertEqual(response.data['new_members_7d_total'], sum(response.data['new_members_7d']))
        self.assertGreaterEqual(response.data['new_members_7d_total'], 3)
        self.assertEqual(response.data['pending_points_redemptions'], 1)
        self.assertEqual(response.data['unanswered_support_rooms'], 1)
        self.assertIsNotNone(response.data['oldest_unanswered_support_at'])
        self.assertIsNotNone(response.data['oldest_pending_redemption_at'])

    def test_recent_activity_kind_filter_and_invalid_kind_ignored(self):
        ActivityEvent.objects.all().delete()
        ActivityEvent.objects.create(
            actor=self.player,
            kind=ActivityEvent.KIND_ACCOUNT,
            action='joined the community',
        )
        ActivityEvent.objects.create(
            actor=self.player,
            kind=ActivityEvent.KIND_REWARD,
            action='requested a reward',
        )
        ActivityEvent.objects.create(
            actor=self.player,
            kind=ActivityEvent.KIND_POST,
            action='published a post',
        )

        self.client.force_authenticate(user=self.staff)

        filtered = self.client.get('/api/analytics/recent-activity/?kind=reward&limit=10')
        self.assertEqual(filtered.status_code, status.HTTP_200_OK)
        self.assertEqual(len(filtered.data), 1)
        self.assertEqual(filtered.data[0]['kind'], 'reward')

        invalid = self.client.get('/api/analytics/recent-activity/?kind=not_a_real_kind&limit=10')
        self.assertEqual(invalid.status_code, status.HTTP_200_OK)
        self.assertEqual(len(invalid.data), 3)
