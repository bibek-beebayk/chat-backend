from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from analytics.models import StaffAuditLog
from .models import Post

User = get_user_model()


class StaffPostsModerationTests(APITestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='staff_mod',
            email='staff_mod@example.com',
            password='Password123!',
            user_type='staff',
        )
        self.player = User.objects.create_user(
            username='player_mod',
            email='player_mod@example.com',
            password='Password123!',
            user_type='player',
        )
        self.post = Post.objects.create(
            author=self.player,
            title='Big Jackpot',
            content='<p>Hit a huge win today!</p>',
            visibility='public',
            is_active=True,
        )

    def test_permissions_and_moderation_actions(self):
        # Non-staff forbidden
        self.client.force_authenticate(user=self.player)
        self.assertEqual(self.client.get('/api/posts/staff/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            self.client.post(f'/api/posts/{self.post.id}/staff-action/', {'action': 'pin'}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Staff moderation
        self.client.force_authenticate(user=self.staff)
        # Hide requires reason
        no_reason = self.client.post(
            f'/api/posts/{self.post.id}/staff-action/',
            {'action': 'hide', 'reason': ''},
            format='json',
        )
        self.assertEqual(no_reason.status_code, status.HTTP_400_BAD_REQUEST)

        # Hide post -> excluded from member feed, visible in staff hidden tab
        hide_res = self.client.post(
            f'/api/posts/{self.post.id}/staff-action/',
            {'action': 'hide', 'reason': 'Spam content'},
            format='json',
        )
        self.assertEqual(hide_res.status_code, status.HTTP_200_OK)

        self.client.force_authenticate(user=self.player)
        member_feed = self.client.get('/api/posts/feed/')
        self.assertEqual(member_feed.status_code, status.HTTP_200_OK)
        self.assertEqual(len(member_feed.data), 0)

        self.client.force_authenticate(user=self.staff)
        hidden_list = self.client.get('/api/posts/staff/?tab=hidden')
        self.assertEqual(hidden_list.status_code, status.HTTP_200_OK)
        self.assertEqual(hidden_list.data['counts']['hidden'], 1)
        self.assertEqual(hidden_list.data['count'], 1)

        # Restore -> back in member feed
        restore_res = self.client.post(
            f'/api/posts/{self.post.id}/staff-action/',
            {'action': 'restore'},
            format='json',
        )
        self.assertEqual(restore_res.status_code, status.HTTP_200_OK)
        self.client.force_authenticate(user=self.player)
        self.assertEqual(len(self.client.get('/api/posts/feed/').data), 1)

        # Pin / unpin / delete
        self.client.force_authenticate(user=self.staff)
        self.assertEqual(
            self.client.post(f'/api/posts/{self.post.id}/staff-action/', {'action': 'pin'}, format='json').status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(self.client.get('/api/posts/staff/?tab=pinned').data['counts']['pinned'], 1)
        self.assertEqual(
            self.client.post(f'/api/posts/{self.post.id}/staff-action/', {'action': 'unpin'}, format='json').status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self.client.post(
                f'/api/posts/{self.post.id}/staff-action/',
                {'action': 'delete', 'reason': 'Policy violation'},
                format='json',
            ).status_code,
            status.HTTP_200_OK,
        )
        self.assertFalse(Post.objects.filter(pk=self.post.id).exists())
        self.assertEqual(StaffAuditLog.objects.filter(target_type='post').count(), 5)
