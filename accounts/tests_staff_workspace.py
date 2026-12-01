from decimal import Decimal

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

from analytics.models import StaffAuditLog
from rewards.models import StreakRedemptionRequest

User = get_user_model()


class StaffMemberWorkspaceTests(APITestCase):
    def setUp(self):
        self.staff = User.objects.create_user(
            username='staff_ws',
            email='staff_ws@example.com',
            password='Password123!',
            user_type='staff',
        )
        self.other_staff = User.objects.create_user(
            username='staff_ws_2',
            email='staff_ws_2@example.com',
            password='Password123!',
            user_type='staff',
        )
        self.player = User.objects.create_user(
            username='player_ws',
            email='player_ws@example.com',
            password='Password123!',
            user_type='player',
            is_verified=True,
        )

    def test_permissions_and_detail_payload(self):
        StreakRedemptionRequest.objects.create(
            user=self.player,
            source=StreakRedemptionRequest.SOURCE_LOGIN_STREAK,
            amount=Decimal('5.00'),
            hi_rollin_username='hr_player_ws',
            status=StreakRedemptionRequest.STATUS_PENDING,
        )

        # Non-staff gets 403
        self.client.force_authenticate(user=self.player)
        self.assertEqual(
            self.client.get(f'/api/auth/staff/users/{self.player.id}/').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Staff gets full workspace detail
        self.client.force_authenticate(user=self.staff)
        res = self.client.get(f'/api/auth/staff/users/{self.player.id}/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['username'], 'player_ws')
        self.assertEqual(res.data['hi_rollin_username'], 'hr_player_ws')
        self.assertEqual(res.data['rewards']['counts']['pending'], 1)
        self.assertEqual(len(res.data['recent_requests']), 1)

        req_list = self.client.get(f'/api/auth/staff/users/{self.player.id}/requests/')
        self.assertEqual(req_list.status_code, status.HTTP_200_OK)
        self.assertEqual(req_list.data['count'], 1)

    def test_notes_validation_and_audit(self):
        self.client.force_authenticate(user=self.staff)
        empty = self.client.post(f'/api/auth/staff/users/{self.player.id}/notes/', {'body': '   '}, format='json')
        self.assertEqual(empty.status_code, status.HTTP_400_BAD_REQUEST)

        too_long = self.client.post(
            f'/api/auth/staff/users/{self.player.id}/notes/',
            {'body': 'a' * 1001},
            format='json',
        )
        self.assertEqual(too_long.status_code, status.HTTP_400_BAD_REQUEST)

        created = self.client.post(
            f'/api/auth/staff/users/{self.player.id}/notes/',
            {'body': 'Verified ID manually'},
            format='json',
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        self.assertTrue(
            StaffAuditLog.objects.filter(
                action=StaffAuditLog.ACTION_NOTE_ADDED,
                target_id=str(self.player.id),
            ).exists()
        )

    def test_deactivate_rules_login_blocked_and_reactivate(self):
        self.client.force_authenticate(user=self.staff)

        # Cannot deactivate self or another staff member
        self_res = self.client.post(
            f'/api/auth/staff/users/{self.staff.id}/deactivate/',
            {'reason': 'test'},
            format='json',
        )
        self.assertEqual(self_res.status_code, status.HTTP_400_BAD_REQUEST)

        other_staff_res = self.client.post(
            f'/api/auth/staff/users/{self.other_staff.id}/deactivate/',
            {'reason': 'test'},
            format='json',
        )
        self.assertEqual(other_staff_res.status_code, status.HTTP_400_BAD_REQUEST)

        # Reason required
        no_reason = self.client.post(
            f'/api/auth/staff/users/{self.player.id}/deactivate/',
            {'reason': ''},
            format='json',
        )
        self.assertEqual(no_reason.status_code, status.HTTP_400_BAD_REQUEST)

        # Deactivate player
        deact = self.client.post(
            f'/api/auth/staff/users/{self.player.id}/deactivate/',
            {'reason': 'Chargeback fraud'},
            format='json',
        )
        self.assertEqual(deact.status_code, status.HTTP_200_OK)
        self.player.refresh_from_db()
        self.assertFalse(self.player.is_active)

        # Deactivated user cannot log in
        self.client.force_authenticate(user=None)
        login_res = self.client.post(
            '/api/auth/login/',
            {'username': 'player_ws', 'password': 'Password123!'},
            format='json',
        )
        self.assertIn(
            login_res.status_code,
            (status.HTTP_400_BAD_REQUEST, status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN),
        )

        # Reactivate + test-user toggle
        self.client.force_authenticate(user=self.staff)
        react = self.client.post(f'/api/auth/staff/users/{self.player.id}/reactivate/')
        self.assertEqual(react.status_code, status.HTTP_200_OK)
        self.player.refresh_from_db()
        self.assertTrue(self.player.is_active)

        toggle_on = self.client.patch(
            f'/api/auth/staff/users/{self.player.id}/test-user/',
            {'is_test_user': True},
            format='json',
        )
        self.assertEqual(toggle_on.status_code, status.HTTP_200_OK)
        self.assertTrue(
            StaffAuditLog.objects.filter(action=StaffAuditLog.ACTION_USER_DEACTIVATED).exists()
        )
        self.assertTrue(
            StaffAuditLog.objects.filter(action=StaffAuditLog.ACTION_USER_REACTIVATED).exists()
        )
        self.assertTrue(
            StaffAuditLog.objects.filter(action=StaffAuditLog.ACTION_USER_TEST_ON).exists()
        )
