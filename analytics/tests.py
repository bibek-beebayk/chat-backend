from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from analytics.admin import StaffAuditLogAdmin
from analytics.audit import log_staff_action
from analytics.models import ActivityEvent, AnalyticsEvent, StaffAuditLog
from announcements.models import Announcement
from chat.models import Message, Room
from points.models import PointsRedemptionRequest
from rewards.models import StreakRedemptionRequest
from django.contrib.admin.sites import AdminSite
from django.test import RequestFactory
from unittest.mock import patch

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


class StaffAuditLogAndBusinessAnalyticsTests(APITestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='staff_audit',
            email='staff_audit@example.com',
            password='Password123!',
            user_type='staff',
        )
        self.player = User.objects.create_user(
            username='player_audit',
            email='player_audit@example.com',
            password='Password123!',
            user_type='player',
        )
        self.player_two = User.objects.create_user(
            username='player_audit_2',
            email='player_audit_2@example.com',
            password='Password123!',
            user_type='player',
        )

    def test_audit_helper_never_raises_and_admin_is_readonly(self):
        with patch('analytics.audit.StaffAuditLog.objects.create', side_effect=RuntimeError('DB down')):
            result = log_staff_action(
                self.staff,
                StaffAuditLog.ACTION_NOTE_ADDED,
                'user',
                str(self.player.id),
                self.player.username,
            )
            self.assertIsNone(result)

        req = RequestFactory().get('/admin/')
        req.user = self.staff
        model_admin = StaffAuditLogAdmin(StaffAuditLog, AdminSite())
        self.assertFalse(model_admin.has_add_permission(req))
        self.assertFalse(model_admin.has_change_permission(req))
        self.assertFalse(model_admin.has_delete_permission(req))

    def test_audit_log_hooks_filters_permissions_and_csv_export(self):
        # Hook 1: streak redemption PATCH
        streak_req = StreakRedemptionRequest.objects.create(
            user=self.player,
            source=StreakRedemptionRequest.SOURCE_LOGIN_STREAK,
            amount=Decimal('5.00'),
            status=StreakRedemptionRequest.STATUS_PENDING,
        )
        self.client.force_authenticate(user=self.staff)
        res = self.client.patch(
            f'/api/rewards/streak/redemptions/{streak_req.id}/',
            {'status': 'approved', 'staff_note': 'Verified'},
            format='json',
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        # Hook 2: points redemption PATCH
        pts_req = PointsRedemptionRequest.objects.create(
            user=self.player,
            points_amount=500,
            hi_rollin_credit_amount=Decimal('5.00'),
            status=PointsRedemptionRequest.STATUS_PENDING,
        )
        res_pts = self.client.patch(
            f'/api/points/redemptions/{pts_req.id}/',
            {'status': 'approved'},
            format='json',
        )
        self.assertEqual(res_pts.status_code, status.HTTP_200_OK)

        # Hook 3: announcement create + delete
        res_ann = self.client.post(
            '/api/announcements/',
            {
                'title': 'Maintenance Window',
                'summary': 'Short downtime',
                'content': 'We will be down for 10 mins.',
                'is_published': True,
            },
            format='json',
        )
        self.assertEqual(res_ann.status_code, status.HTTP_201_CREATED)
        ann_id = res_ann.data['id']
        res_del = self.client.delete(f'/api/announcements/{ann_id}/')
        self.assertEqual(res_del.status_code, status.HTTP_204_NO_CONTENT)

        # Permissions: player gets 403
        self.client.force_authenticate(user=self.player)
        self.assertEqual(self.client.get('/api/staff/activity-log/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/staff/activity-log/export/').status_code, status.HTTP_403_FORBIDDEN)

        # Staff list & filters
        self.client.force_authenticate(user=self.staff)
        all_logs = self.client.get('/api/staff/activity-log/')
        self.assertEqual(all_logs.status_code, status.HTTP_200_OK)
        self.assertEqual(all_logs.data['count'], 4)

        red_logs = self.client.get('/api/staff/activity-log/?action_group=redemptions')
        self.assertEqual(red_logs.data['count'], 2)

        ann_logs = self.client.get('/api/staff/activity-log/?action_group=announcements&search=Maintenance')
        self.assertEqual(ann_logs.data['count'], 2)

        # CSV export
        csv_res = self.client.get('/api/staff/activity-log/export/?action_group=redemptions')
        self.assertEqual(csv_res.status_code, status.HTTP_200_OK)
        self.assertIn('text/csv', csv_res['Content-Type'])
        body = csv_res.content.decode('utf-8')
        self.assertIn('Approved redemption', body)

    def test_business_analytics_kpis_funnel_and_permissions(self):
        now = timezone.now()
        # Analytics events for funnel: 3 visitors -> 2 registered -> 2 returned (2+ logins)
        AnalyticsEvent.objects.create(event_type=AnalyticsEvent.EVENT_PAGE_VIEW, anonymous_id='anon-1')
        AnalyticsEvent.objects.create(event_type=AnalyticsEvent.EVENT_PAGE_VIEW, user=self.player)
        AnalyticsEvent.objects.create(event_type=AnalyticsEvent.EVENT_PAGE_VIEW, user=self.player_two)
        AnalyticsEvent.objects.create(event_type=AnalyticsEvent.EVENT_REGISTER, user=self.player)
        AnalyticsEvent.objects.create(event_type=AnalyticsEvent.EVENT_REGISTER, user=self.player_two)
        AnalyticsEvent.objects.create(event_type=AnalyticsEvent.EVENT_LOGIN, user=self.player)
        AnalyticsEvent.objects.create(event_type=AnalyticsEvent.EVENT_LOGIN, user=self.player)
        AnalyticsEvent.objects.create(event_type=AnalyticsEvent.EVENT_LOGIN, user=self.player_two)
        AnalyticsEvent.objects.create(event_type=AnalyticsEvent.EVENT_LOGIN, user=self.player_two)

        # 1 completed streak ($5), 1 completed points ($10), 2 rejected with same normalized reason
        completed_streak = StreakRedemptionRequest.objects.create(
            user=self.player,
            source=StreakRedemptionRequest.SOURCE_LOGIN_STREAK,
            amount=Decimal('5.00'),
            status=StreakRedemptionRequest.STATUS_COMPLETED,
            reviewed_at=now - timedelta(hours=2),
            completed_at=now - timedelta(hours=1),
        )
        StreakRedemptionRequest.objects.filter(pk=completed_streak.pk).update(created_at=now - timedelta(hours=6))

        completed_points = PointsRedemptionRequest.objects.create(
            user=self.player,
            points_amount=1000,
            hi_rollin_credit_amount=Decimal('10.00'),
            status=PointsRedemptionRequest.STATUS_COMPLETED,
            reviewed_at=now - timedelta(hours=2),
            completed_at=now - timedelta(hours=1),
        )
        PointsRedemptionRequest.objects.filter(pk=completed_points.pk).update(created_at=now - timedelta(hours=4))

        StreakRedemptionRequest.objects.create(
            user=self.player_two,
            source=StreakRedemptionRequest.SOURCE_SCRATCH_BONUS,
            amount=Decimal('5.00'),
            status=StreakRedemptionRequest.STATUS_REJECTED,
            staff_note='Duplicate request',
            reviewed_at=now - timedelta(hours=1),
        )
        StreakRedemptionRequest.objects.create(
            user=self.player_two,
            source=StreakRedemptionRequest.SOURCE_WIN_BONUS,
            amount=Decimal('5.00'),
            status=StreakRedemptionRequest.STATUS_REJECTED,
            staff_note='  duplicate request ',
            reviewed_at=now - timedelta(hours=1),
        )

        # Player forbidden
        self.client.force_authenticate(user=self.player)
        self.assertEqual(self.client.get('/api/analytics/business/?days=7').status_code, status.HTTP_403_FORBIDDEN)

        # Staff succeeds
        self.client.force_authenticate(user=self.staff)
        res = self.client.get('/api/analytics/business/?days=7')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        kpis = res.data['kpis']
        self.assertEqual(kpis['paid_out'], '15.00')
        self.assertEqual(kpis['requests_total'], 4)
        self.assertEqual(kpis['paid_count'], 2)
        self.assertEqual(kpis['rejected_count'], 2)
        self.assertEqual(kpis['approval_rate'], 50.0)
        self.assertAlmostEqual(kpis['median_hours_to_approve'], 3.0, places=1)
        self.assertGreaterEqual(len(res.data['paid_out_by_day']), 7)

        funnel_counts = [step['count'] for step in res.data['funnel']]
        self.assertEqual(funnel_counts, [3, 2, 2, 2, 1])
        self.assertEqual(res.data['rejection_reasons'][0]['count'], 2)
        self.assertEqual(res.data['rejection_reasons'][0]['reason'].lower(), 'duplicate request')
