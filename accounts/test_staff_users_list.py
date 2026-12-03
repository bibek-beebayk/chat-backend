from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from analytics.models import StaffAuditLog

User = get_user_model()


class StaffUsersListAndActionsTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.staff = User.objects.create_user(
            username='staff_mgr',
            email='staff@rollin.test',
            password='pw',
            user_type='staff',
            first_name='Staff',
            last_name='Manager',
            is_verified=True,
            is_active=True,
        )
        self.superuser = User.objects.create_user(
            username='super_mgr',
            email='super@rollin.test',
            password='pw',
            user_type='staff',
            is_superuser=True,
            is_staff=True,
            is_verified=True,
            is_active=True,
        )
        self.other_staff = User.objects.create_user(
            username='other_staff',
            email='otherstaff@rollin.test',
            password='pw',
            user_type='staff',
            is_verified=True,
            is_active=True,
        )
        self.p_active = User.objects.create_user(
            username='zoe_player',
            email='b_zoe@rollin.test',
            password='pw',
            user_type='player',
            first_name='Zoe',
            last_name='Alpha',
            is_verified=True,
            is_active=True,
            external_user_id='HR-1001',
        )
        self.p_never = User.objects.create_user(
            username='amy_never',
            email='a_amy@rollin.test',
            password='pw',
            user_type='player',
            first_name='amy',
            last_name='Never',
            is_verified=True,
            is_active=True,
        )
        self.p_inactive = User.objects.create_user(
            username='bob_inactive',
            email='c_bob@rollin.test',
            password='pw',
            user_type='player',
            first_name='=CMD',
            last_name='Inject',
            is_verified=False,
            is_active=False,
        )
        self.agent_unverified = User.objects.create_user(
            username='carol_agent',
            email='d_carol@rollin.test',
            password='pw',
            user_type='agent',
            first_name='Carol',
            last_name='Agent',
            is_verified=False,
            is_active=True,
        )

        # Deterministic timestamps
        User.objects.filter(id=self.p_active.id).update(
            date_joined=self.now - timedelta(days=40),
            last_login=self.now - timedelta(hours=1),
        )
        User.objects.filter(id=self.p_never.id).update(
            date_joined=self.now - timedelta(days=2),
            last_login=None,
        )
        User.objects.filter(id=self.p_inactive.id).update(
            date_joined=self.now - timedelta(days=15),
            last_login=self.now - timedelta(days=10),
        )
        User.objects.filter(id=self.agent_unverified.id).update(
            date_joined=self.now - timedelta(days=5),
            last_login=self.now - timedelta(days=2),
        )
        User.objects.filter(id=self.staff.id).update(
            date_joined=self.now - timedelta(days=60),
            last_login=self.now - timedelta(minutes=10),
        )
        User.objects.filter(id=self.superuser.id).update(
            date_joined=self.now - timedelta(days=59),
            last_login=self.now - timedelta(minutes=20),
        )
        User.objects.filter(id=self.other_staff.id).update(
            date_joined=self.now - timedelta(days=58),
            last_login=None,
        )

        self.client = APIClient()
        self.client.force_authenticate(user=self.staff)

    def test_permissions_non_staff_forbidden(self):
        c = APIClient()
        c.force_authenticate(user=self.p_active)
        self.assertEqual(c.get('/api/auth/users/').status_code, 403)
        self.assertEqual(c.get('/api/auth/users/export/').status_code, 403)
        self.assertEqual(
            c.post(f'/api/auth/staff/users/{self.p_never.id}/status/', {'is_active': False}, format='json').status_code,
            403,
        )

    def test_stats_never_logged_in_and_filters(self):
        resp = self.client.get('/api/auth/users/?login=never')
        self.assertEqual(resp.status_code, 200)
        ids = [u['id'] for u in resp.data['results']]
        self.assertIn(self.p_never.id, ids)
        self.assertIn(self.other_staff.id, ids)
        self.assertNotIn(self.p_active.id, ids)
        # Stats are always computed over full unfiltered base set
        self.assertEqual(resp.data['stats']['never_logged_in'], 2)
        self.assertEqual(resp.data['stats']['total'], 7)
        self.assertEqual(resp.data['meta']['filtered_count'], 2)

        # Joined 7d
        resp_7d = self.client.get('/api/auth/users/?joined=7d')
        ids_7d = {u['id'] for u in resp_7d.data['results']}
        self.assertEqual(ids_7d, {self.p_never.id, self.agent_unverified.id})

        # Separate active + verified override legacy status
        resp_av = self.client.get('/api/auth/users/?active=active&verified=unverified')
        ids_av = [u['id'] for u in resp_av.data['results']]
        self.assertEqual(ids_av, [self.agent_unverified.id])

        # Legacy status still works
        resp_legacy = self.client.get('/api/auth/users/?status=inactive')
        self.assertEqual([u['id'] for u in resp_legacy.data['results']], [self.p_inactive.id])

    def test_ordering_options_and_nulls(self):
        # last_login_desc: logged in descending, nulls last
        r_ll = self.client.get('/api/auth/users/?ordering=last_login_desc&user_type=player')
        self.assertEqual(
            [u['id'] for u in r_ll.data['results']],
            [self.p_active.id, self.p_inactive.id, self.p_never.id],
        )

        # never_logged_in_first: nulls first, then newest_joined
        r_nl = self.client.get('/api/auth/users/?ordering=never_logged_in_first&user_type=player')
        self.assertEqual(
            [u['id'] for u in r_nl.data['results']],
            [self.p_never.id, self.p_inactive.id, self.p_active.id],
        )

        # needs_attention_first: inactive -> unverified -> never logged in -> newest_joined
        r_att = self.client.get('/api/auth/users/?ordering=needs_attention_first')
        ids_att = [u['id'] for u in r_att.data['results']]
        self.assertEqual(ids_att[0], self.p_inactive.id)
        self.assertEqual(ids_att[1], self.agent_unverified.id)
        self.assertIn(ids_att[2], (self.p_never.id, self.other_staff.id))

        # email_asc case-insensitive
        r_em = self.client.get('/api/auth/users/?ordering=email_asc&user_type=player')
        self.assertEqual(
            [u['id'] for u in r_em.data['results']],
            [self.p_never.id, self.p_active.id, self.p_inactive.id],
        )

        # unknown ordering falls back to newest_joined
        r_unk = self.client.get('/api/auth/users/?ordering=does_not_exist&user_type=player')
        self.assertEqual(
            [u['id'] for u in r_unk.data['results']],
            [self.p_never.id, self.p_inactive.id, self.p_active.id],
        )

    def test_csv_export_escapes_formula_injection(self):
        resp = self.client.get('/api/auth/users/export/?user_type=player&ordering=oldest_joined')
        self.assertEqual(resp.status_code, 200)
        body = b''.join(resp.streaming_content).decode('utf-8')
        self.assertIn("'=CMD Inject", body)
        self.assertIn('HR-1001', body)

    def test_status_toggle_permissions_and_audit(self):
        # Cannot deactivate self
        r_self = self.client.post(
            f'/api/auth/staff/users/{self.staff.id}/status/',
            {'is_active': False},
            format='json',
        )
        self.assertEqual(r_self.status_code, 400)

        # Regular staff cannot change another staff user
        r_staff = self.client.post(
            f'/api/auth/staff/users/{self.other_staff.id}/status/',
            {'is_active': False},
            format='json',
        )
        self.assertEqual(r_staff.status_code, 403)

        # Regular staff CAN deactivate a player and it writes an audit log entry
        r_ok = self.client.post(
            f'/api/auth/staff/users/{self.p_active.id}/status/',
            {'is_active': False},
            format='json',
        )
        self.assertEqual(r_ok.status_code, 200)
        self.p_active.refresh_from_db()
        self.assertFalse(self.p_active.is_active)
        self.assertTrue(
            StaffAuditLog.objects.filter(
                action=StaffAuditLog.ACTION_USER_DEACTIVATED,
                target_id=str(self.p_active.id),
            ).exists()
        )

        # Superuser CAN change another staff user
        sc = APIClient()
        sc.force_authenticate(user=self.superuser)
        r_su = sc.post(
            f'/api/auth/staff/users/{self.other_staff.id}/status/',
            {'is_active': False},
            format='json',
        )
        self.assertEqual(r_su.status_code, 200)
        self.other_staff.refresh_from_db()
        self.assertFalse(self.other_staff.is_active)
