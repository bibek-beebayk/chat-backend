from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from notifications.models import Notification
from .models import Announcement, AnnouncementRead

User = get_user_model()


class AnnouncementsBackendTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='ann_staff',
            email='ann_staff@example.com',
            password='Password123!',
            user_type='staff',
        )
        self.player = User.objects.create_user(
            username='ann_player',
            email='ann_player@example.com',
            password='Password123!',
            user_type='player',
        )
        self.agent = User.objects.create_user(
            username='ann_agent',
            email='ann_agent@example.com',
            password='Password123!',
            user_type='agent',
        )
        self.inactive_player = User.objects.create_user(
            username='ann_inactive',
            email='ann_inactive@example.com',
            password='Password123!',
            user_type='player',
            is_active=False,
        )
        self.staff_client = APIClient()
        self.staff_client.force_authenticate(user=self.staff)
        self.player_client = APIClient()
        self.player_client.force_authenticate(user=self.player)

    def test_status_computation(self):
        now = timezone.now()
        draft = Announcement.objects.create(title='Draft', is_published=False)
        scheduled = Announcement.objects.create(
            title='Scheduled',
            is_published=True,
            published_at=now + timedelta(hours=2),
        )
        expired = Announcement.objects.create(
            title='Expired',
            is_published=True,
            published_at=now - timedelta(days=2),
            expires_at=now - timedelta(hours=1),
        )
        live = Announcement.objects.create(
            title='Live',
            is_published=True,
            published_at=now - timedelta(hours=1),
            expires_at=now + timedelta(hours=4),
        )

        self.assertEqual(draft.computed_status(now=now), 'draft')
        self.assertEqual(scheduled.computed_status(now=now), 'scheduled')
        self.assertEqual(expired.computed_status(now=now), 'expired')
        self.assertEqual(live.computed_status(now=now), 'live')

        resp = self.staff_client.get('/api/announcements/manage/')
        self.assertEqual(resp.status_code, 200)
        by_title = {item['title']: item for item in resp.data}
        self.assertEqual(by_title['Draft']['status'], 'draft')
        self.assertEqual(by_title['Scheduled']['status'], 'scheduled')
        self.assertEqual(by_title['Expired']['status'], 'expired')
        self.assertEqual(by_title['Live']['status'], 'live')
        self.assertEqual(by_title['Live']['audience_size'], 3)  # 3 active users

    def test_pin_limit_max_three(self):
        pinned_items = [
            Announcement.objects.create(title=f'Pinned {i}', is_pinned=True, is_published=True)
            for i in range(3)
        ]

        # Editing an already-pinned announcement still succeeds
        edit_resp = self.staff_client.patch(
            f'/api/announcements/{pinned_items[0].id}/',
            {'title': 'Pinned 0 edited', 'is_pinned': True},
            format='json',
        )
        self.assertEqual(edit_resp.status_code, 200)

        # Creating a 4th pinned announcement fails with 400 and expected message
        create_resp = self.staff_client.post(
            '/api/announcements/',
            {'title': 'Pinned 4', 'is_pinned': True, 'is_published': True},
            format='json',
        )
        self.assertEqual(create_resp.status_code, 400)
        self.assertIn('Only 3 announcements can be pinned. Unpin one first.', str(create_resp.data))

        # Unpinning one allows pinning a new one
        unpin_resp = self.staff_client.patch(
            f'/api/announcements/{pinned_items[0].id}/',
            {'is_pinned': False},
            format='json',
        )
        self.assertEqual(unpin_resp.status_code, 200)

        retry_resp = self.staff_client.post(
            '/api/announcements/',
            {'title': 'Pinned 4 ok', 'is_pinned': True, 'is_published': True},
            format='json',
        )
        self.assertEqual(retry_resp.status_code, 201)

    def test_expired_hidden_from_members_and_pinned(self):
        now = timezone.now()
        live = Announcement.objects.create(
            title='Active Pinned',
            is_published=True,
            is_pinned=True,
            published_at=now - timedelta(hours=1),
            expires_at=now + timedelta(hours=2),
        )
        expired = Announcement.objects.create(
            title='Expired Pinned',
            is_published=True,
            is_pinned=True,
            published_at=now - timedelta(days=2),
            expires_at=now - timedelta(minutes=5),
        )

        list_resp = self.player_client.get('/api/announcements/')
        self.assertEqual(list_resp.status_code, 200)
        list_ids = [item['id'] for item in list_resp.data]
        self.assertIn(live.id, list_ids)
        self.assertNotIn(expired.id, list_ids)

        pinned_resp = self.player_client.get('/api/announcements/pinned/')
        self.assertEqual(pinned_resp.status_code, 200)
        pinned_ids = [item['id'] for item in pinned_resp.data]
        self.assertIn(live.id, pinned_ids)
        self.assertNotIn(expired.id, pinned_ids)

        manage_resp = self.staff_client.get('/api/announcements/manage/?status=expired')
        self.assertEqual(manage_resp.status_code, 200)
        manage_ids = [item['id'] for item in manage_resp.data]
        self.assertEqual(manage_ids, [expired.id])

    def test_read_endpoint_idempotent_and_counts(self):
        ann = Announcement.objects.create(
            title='Readable',
            is_published=True,
            audience=Announcement.AUDIENCE_PLAYERS,
        )

        before = self.player_client.get('/api/announcements/')
        self.assertEqual(before.status_code, 200)
        self.assertFalse(before.data[0]['is_read'])

        r1 = self.player_client.post(f'/api/announcements/{ann.id}/read/')
        r2 = self.player_client.post(f'/api/announcements/{ann.id}/read/')
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(AnnouncementRead.objects.filter(announcement=ann, user=self.player).count(), 1)

        after = self.player_client.get('/api/announcements/')
        self.assertTrue(after.data[0]['is_read'])

        manage = self.staff_client.get('/api/announcements/manage/')
        item = next(x for x in manage.data if x['id'] == ann.id)
        self.assertEqual(item['read_count'], 1)
        self.assertEqual(item['audience_size'], 1)  # only 1 active player

    @patch('announcements.services.send_push_notification', return_value=0)
    def test_notify_only_once_on_publish_and_command(self, _mock_push):
        # Create draft with notify_on_publish=True -> no notification yet
        resp = self.staff_client.post(
            '/api/announcements/',
            {
                'title': 'Big Bonus Drop',
                'summary': 'Claim your weekend reward.',
                'audience': 'players',
                'is_published': False,
                'notify_on_publish': True,
            },
            format='json',
        )
        self.assertEqual(resp.status_code, 201)
        ann_id = resp.data['id']
        self.assertEqual(Notification.objects.count(), 0)

        # Publish -> notifies active players once
        pub1 = self.staff_client.post(f'/api/announcements/{ann_id}/publish/')
        self.assertEqual(pub1.status_code, 200)
        self.assertIsNotNone(pub1.data['notified_at'])
        self.assertEqual(Notification.objects.filter(user=self.player).count(), 1)
        self.assertEqual(Notification.objects.filter(user=self.agent).count(), 0)
        self.assertEqual(Notification.objects.filter(user=self.inactive_player).count(), 0)

        # Re-publishing or editing or running scheduled command does NOT notify again
        pub2 = self.staff_client.post(f'/api/announcements/{ann_id}/publish/')
        self.assertEqual(pub2.status_code, 200)
        self.staff_client.patch(
            f'/api/announcements/{ann_id}/',
            {'summary': 'Updated summary'},
            format='json',
        )
        call_command('send_scheduled_announcements')
        self.assertEqual(Notification.objects.filter(user=self.player).count(), 1)

    @patch('announcements.services.send_push_notification', return_value=0)
    def test_scheduled_command_and_actions(self, _mock_push):
        now = timezone.now()
        due = Announcement.objects.create(
            title='Scheduled Due',
            summary='Now live',
            audience=Announcement.AUDIENCE_ALL,
            is_published=True,
            published_at=now - timedelta(minutes=1),
            notify_on_publish=True,
            notified_at=None,
        )
        call_command('send_scheduled_announcements')
        due.refresh_from_db()
        self.assertIsNotNone(due.notified_at)
        self.assertEqual(Notification.objects.filter(link=f'/announcements/{due.id}').count(), 3)

        # Duplicate creates draft copy without notified_at or pin
        dup_resp = self.staff_client.post(f'/api/announcements/{due.id}/duplicate/')
        self.assertEqual(dup_resp.status_code, 201)
        self.assertEqual(dup_resp.data['title'], 'Scheduled Due (copy)')
        self.assertEqual(dup_resp.data['status'], 'draft')
        self.assertFalse(dup_resp.data['is_pinned'])
        self.assertIsNone(dup_resp.data['notified_at'])

        # Unpublish turns live into draft
        unpub_resp = self.staff_client.post(f'/api/announcements/{due.id}/unpublish/')
        self.assertEqual(unpub_resp.status_code, 200)
        self.assertEqual(unpub_resp.data['status'], 'draft')
