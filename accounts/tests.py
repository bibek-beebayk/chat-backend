from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from points.models import PointAction, PointsBalance, PointsLedgerEntry
from xp.models import XPAction, XPBalance, XPLedgerEntry
from .services import grant_daily_login_rewards, grant_registration_rewards


class GrantRegistrationRewardsTests(TestCase):
    """
    These rely on the seed migrations (points.0006_seed_redemption_config_and_actions,
    xp.0002_seed_xp_actions) having already created the 'registration_bonus'
    / 'registration' action rows - exactly the state a real deploy is in.
    """

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='reg-player',
            email='reg-player@example.com',
            password='test-pass-123',
            user_type='player',
        )

    def test_grants_both_rp_and_xp(self):
        grant_registration_rewards(self.user)

        rp_balance = PointsBalance.objects.get(user=self.user)
        xp_balance = XPBalance.objects.get(user=self.user)
        self.assertEqual(rp_balance.balance, 1000)
        self.assertEqual(xp_balance.total_xp, 10)

    def test_is_idempotent_across_repeated_calls(self):
        grant_registration_rewards(self.user)
        grant_registration_rewards(self.user)

        self.assertEqual(PointsBalance.objects.get(user=self.user).balance, 1000)
        self.assertEqual(XPBalance.objects.get(user=self.user).total_xp, 10)
        self.assertEqual(
            PointsLedgerEntry.objects.filter(user=self.user, idempotency_key=f'registration:{self.user.id}').count(),
            1,
        )
        self.assertEqual(
            XPLedgerEntry.objects.filter(user=self.user, idempotency_key=f'registration:{self.user.id}').count(),
            1,
        )

    def test_misconfigured_xp_action_rolls_back_the_rp_award_too(self):
        # Prove the RP+XP pair is genuinely atomic: if XP fails, RP must not
        # have landed either, even though award_points() is called first.
        XPAction.objects.filter(slug='registration').update(is_active=False)

        with self.assertRaises(XPAction.DoesNotExist):
            grant_registration_rewards(self.user)

        self.assertFalse(PointsBalance.objects.filter(user=self.user).exists())
        self.assertFalse(XPBalance.objects.filter(user=self.user).exists())
        self.assertEqual(PointsLedgerEntry.objects.filter(user=self.user).count(), 0)


class GrantDailyLoginRewardsTests(TestCase):
    def setUp(self):
        self.player = get_user_model().objects.create_user(
            username='login-player',
            email='login-player@example.com',
            password='test-pass-123',
            user_type='player',
        )
        self.staff = get_user_model().objects.create_user(
            username='login-staff',
            email='login-staff@example.com',
            password='test-pass-123',
            user_type='staff',
        )

    def test_awards_xp_once_per_day(self):
        grant_daily_login_rewards(self.player)
        grant_daily_login_rewards(self.player)

        self.assertEqual(XPBalance.objects.get(user=self.player).total_xp, 10)
        key = f'daily_login:{self.player.id}:{timezone.localdate().isoformat()}'
        self.assertEqual(XPLedgerEntry.objects.filter(user=self.player, idempotency_key=key).count(), 1)

    def test_does_not_award_rp(self):
        # Doc's RP-earning-activity list doesn't include daily login -
        # XP-only, must not touch the points balance at all.
        grant_daily_login_rewards(self.player)
        self.assertFalse(PointsBalance.objects.filter(user=self.player).exists())

    def test_staff_and_agent_never_get_daily_login_xp(self):
        grant_daily_login_rewards(self.staff)
        self.assertFalse(XPBalance.objects.filter(user=self.staff).exists())

    def test_swallows_misconfiguration_without_raising(self):
        XPAction.objects.filter(slug='daily_login').update(is_active=False)
        grant_daily_login_rewards(self.player)  # must not raise
        self.assertFalse(XPBalance.objects.filter(user=self.player).exists())


class LoginHardeningTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.core.management import call_command
        call_command('createcachetable', verbosity=0)

    def setUp(self):
        from django.core.cache import cache
        from rest_framework.test import APIClient

        cache.clear()
        self.client = APIClient()
        self.login_url = '/api/auth/login/'
        self.resend_otp_url = '/api/auth/resend-otp/'

        self.active_user = get_user_model().objects.create_user(
            username='active_player',
            email='active@example.com',
            password='RightPassword123!',
            user_type='player',
            is_active=True,
        )
        self.unverified_user = get_user_model().objects.create_user(
            username='unverified_player',
            email='unverified@example.com',
            password='RightPassword123!',
            user_type='player',
            is_active=False,
        )

    def test_wrong_password_returns_401_invalid_credentials(self):
        response = self.client.post(
            self.login_url,
            {'username': 'active_player', 'password': 'WrongPassword!'},
            format='json',
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.json(),
            {
                'status': 'error',
                'code': 'invalid_credentials',
                'message': 'Incorrect username, email or password. Please try again.',
                'errors': None,
            },
        )

    def test_unknown_user_returns_identical_401_body(self):
        wrong_pw_resp = self.client.post(
            self.login_url,
            {'username': 'active_player', 'password': 'WrongPassword!'},
            format='json',
        )
        unknown_resp = self.client.post(
            self.login_url,
            {'username': 'does_not_exist_user', 'password': 'WrongPassword!'},
            format='json',
        )
        self.assertEqual(unknown_resp.status_code, 401)
        self.assertEqual(unknown_resp.json(), wrong_pw_resp.json())

    def test_unverified_user_with_right_password_returns_403_email_not_verified(self):
        response = self.client.post(
            self.login_url,
            {'username': 'unverified_player', 'password': 'RightPassword123!'},
            format='json',
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.json(),
            {
                'status': 'error',
                'code': 'email_not_verified',
                'message': "Your email isn't verified yet. Enter the code we sent to finish signing up.",
                'errors': {'email': 'unverified@example.com'},
            },
        )

    def test_unverified_user_with_wrong_password_returns_generic_401(self):
        response = self.client.post(
            self.login_url,
            {'username': 'unverified@example.com', 'password': 'WrongPassword!'},
            format='json',
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.json(),
            {
                'status': 'error',
                'code': 'invalid_credentials',
                'message': 'Incorrect username, email or password. Please try again.',
                'errors': None,
            },
        )

    def test_sixth_attempt_for_same_identifier_returns_429_with_retry_after(self):
        for _ in range(5):
            resp = self.client.post(
                self.login_url,
                {'username': 'active_player', 'password': 'WrongPassword!'},
                format='json',
            )
            self.assertEqual(resp.status_code, 401)

        throttled = self.client.post(
            self.login_url,
            {'username': '  ACTIVE_PLAYER  ', 'password': 'WrongPassword!'},
            format='json',
        )
        self.assertEqual(throttled.status_code, 429)
        body = throttled.json()
        self.assertEqual(body['status'], 'error')
        self.assertEqual(body['code'], 'throttled')
        self.assertEqual(
            body['message'],
            'Too many login attempts. Please wait before trying again.',
        )
        self.assertIsNone(body['errors'])
        self.assertIsInstance(body['retry_after'], int)
        self.assertGreater(body['retry_after'], 0)
        self.assertIn('Retry-After', throttled)
        self.assertEqual(throttled['Retry-After'], str(body['retry_after']))

    def test_resend_otp_works_for_unverified_user(self):
        from unittest.mock import patch

        with patch('accounts.views.send_otp_email', return_value=True):
            response = self.client.post(
                self.resend_otp_url,
                {'email': 'unverified@example.com'},
                format='json',
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'success')


class RegisterDuplicateTests(TestCase):
    """Duplicate username/email must return 400 with a specific message, never 500."""

    URL = '/api/auth/register/'

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        get_user_model().objects.create_user(
            username='taken', email='taken@example.com', password='test-pass-123', user_type='player',
        )

    def _payload(self, **overrides):
        data = {
            'username': 'fresh', 'email': 'fresh@example.com',
            'password': 'test-pass-123', 'confirm_password': 'test-pass-123',
            'user_type': 'player',
        }
        data.update(overrides)
        return data

    def test_duplicate_email_returns_specific_400(self):
        response = self.client.post(self.URL, self._payload(email='taken@example.com'), format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('email already exists', response.data['message'])
        self.assertIn('email', response.data['errors'])

    def test_duplicate_email_is_case_insensitive(self):
        response = self.client.post(self.URL, self._payload(email='TAKEN@Example.com'), format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('email', response.data['errors'])

    def test_duplicate_username_returns_specific_400(self):
        response = self.client.post(self.URL, self._payload(username='taken'), format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('username is already taken', response.data['message'])
        self.assertIn('username', response.data['errors'])

    def test_password_mismatch_still_reports_message(self):
        response = self.client.post(self.URL, self._payload(confirm_password='nope-nope'), format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['message'], 'Passwords do not match.')


class HomeIntroVideoTests(TestCase):
    URL = '/api/auth/intro-video/'

    def setUp(self):
        import tempfile
        from django.test import override_settings
        from rest_framework.test import APIClient

        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        self._media_override = override_settings(MEDIA_ROOT=self._tmpdir.name)
        self._media_override.enable()
        self.addCleanup(self._media_override.disable)

        self.client = APIClient()
        self.player = get_user_model().objects.create_user(
            username='intro_player',
            email='intro_player@example.com',
            password='test-pass-123',
            user_type='player',
        )

    def _mp4(self, name='intro.mp4'):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile(name, b'fake-mp4-bytes', content_type='video/mp4')

    def _vtt(self, name='captions.vtt'):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile(name, b'WEBVTT\n\n00:00.000 --> 00:01.000\nHi\n', content_type='text/vtt')

    def test_singleton_and_revision_behavior(self):
        from .models import HomeIntroVideo

        solo = HomeIntroVideo.get_solo()
        self.assertEqual(solo.pk, 1)
        self.assertEqual(solo.revision, 1)

        second = HomeIntroVideo(title='Second attempt')
        second.save()
        self.assertEqual(HomeIntroVideo.objects.count(), 1)

        # First upload keeps revision at 1
        solo = HomeIntroVideo.get_solo()
        solo.video_landscape = self._mp4('v1.mp4')
        solo.save()
        solo.refresh_from_db()
        self.assertEqual(solo.revision, 1)

        # Changing only title does not bump revision
        solo.title = 'Updated title'
        solo.save()
        solo.refresh_from_db()
        self.assertEqual(solo.revision, 1)

        # Replacing video bumps revision
        solo.video_landscape = self._mp4('v2.mp4')
        solo.save()
        solo.refresh_from_db()
        self.assertEqual(solo.revision, 2)

    def test_endpoint_requires_auth(self):
        response = self.client.get(self.URL)
        self.assertIn(response.status_code, (401, 403))

    def test_endpoint_empty_when_missing_inactive_or_no_videos(self):
        from .models import HomeIntroVideo

        self.client.force_authenticate(user=self.player)

        # Missing row
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {})
        self.assertEqual(resp['Cache-Control'], 'private, no-store')

        # Inactive row with video
        intro = HomeIntroVideo.get_solo()
        intro.is_active = False
        intro.video_landscape = self._mp4('inactive.mp4')
        intro.save()
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {})

        # Active row with no videos
        HomeIntroVideo.objects.filter(pk=1).update(is_active=True, video_landscape='', video_portrait='')
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data, {})

    def test_endpoint_returns_expected_payload_and_keys(self):
        from .models import HomeIntroVideo

        intro = HomeIntroVideo.get_solo()
        intro.is_active = True
        intro.title = 'Welcome to Rollin'
        intro.duration_seconds = 32
        intro.video_landscape = self._mp4('desk.mp4')
        intro.captions = self._vtt('en.vtt')
        intro.save()

        self.client.force_authenticate(user=self.player)
        resp = self.client.get(self.URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Cache-Control'], 'private, no-store')

        expected_keys = {'revision', 'title', 'duration_seconds', 'landscape', 'portrait', 'captions'}
        self.assertEqual(set(resp.data.keys()), expected_keys)
        self.assertEqual(resp.data['revision'], 1)
        self.assertEqual(resp.data['title'], 'Welcome to Rollin')
        self.assertEqual(resp.data['duration_seconds'], 32)
        self.assertIsNotNone(resp.data['landscape'])
        self.assertTrue(resp.data['landscape']['video'].startswith('http'))
        self.assertIsNone(resp.data['landscape']['poster'])
        self.assertIsNone(resp.data['portrait'])
        self.assertTrue(resp.data['captions'].startswith('http'))

    def test_validators_reject_invalid_files(self):
        from django.core.exceptions import ValidationError
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import HomeIntroVideo, validate_intro_image_size

        intro = HomeIntroVideo.get_solo()
        intro.video_landscape = SimpleUploadedFile('bad.txt', b'not a video', content_type='text/plain')
        with self.assertRaises(ValidationError):
            intro.full_clean()

        big_image = SimpleUploadedFile('huge.png', b'x' * (2 * 1024 * 1024 + 1), content_type='image/png')
        with self.assertRaises(ValidationError):
            validate_intro_image_size(big_image)

        intro2 = HomeIntroVideo(captions=SimpleUploadedFile('subs.srt', b'1\n00:00:00,000 --> 00:00:01,000\nhi'))
        with self.assertRaises(ValidationError):
            intro2.full_clean()

    def test_admin_add_permission_false_once_row_exists(self):
        from django.contrib.admin.sites import AdminSite
        from django.test import RequestFactory
        from .admin import HomeIntroVideoAdmin
        from .models import HomeIntroVideo

        admin_obj = HomeIntroVideoAdmin(HomeIntroVideo, AdminSite())
        request = RequestFactory().get('/admin/accounts/homeintrovideo/')
        request.user = self.player

        HomeIntroVideo.objects.all().delete()
        self.assertTrue(admin_obj.has_add_permission(request))

        HomeIntroVideo.get_solo()
        self.assertFalse(admin_obj.has_add_permission(request))
        self.assertFalse(admin_obj.has_delete_permission(request))
