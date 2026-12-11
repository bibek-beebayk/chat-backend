from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from .models import Message, Room, SupportRoom

User = get_user_model()


class SupportDeskTests(APITestCase):
    def setUp(self):
        self.staff1 = User.objects.create_user(
            username='staff_desk_1',
            email='staff_desk_1@example.com',
            password='Password123!',
            user_type='staff',
            is_test_user=False,
        )
        self.staff2 = User.objects.create_user(
            username='staff_desk_2',
            email='staff_desk_2@example.com',
            password='Password123!',
            user_type='staff',
            is_test_user=False,
        )
        self.player1 = User.objects.create_user(
            username='player_desk_1',
            email='player_desk_1@example.com',
            password='Password123!',
            user_type='player',
            is_test_user=False,
        )
        self.player2 = User.objects.create_user(
            username='player_desk_2',
            email='player_desk_2@example.com',
            password='Password123!',
            user_type='player',
            is_test_user=False,
        )
        self.agent1 = User.objects.create_user(
            username='agent_desk_1',
            email='agent_desk_1@example.com',
            password='Password123!',
            user_type='agent',
            is_test_user=False,
        )

        self.station_player = SupportRoom.objects.create(
            name='Player Support 1',
            room_type='player',
            is_active=False,
            is_test_room=False,
        )
        self.station_agent = SupportRoom.objects.create(
            name='Agent Support 1',
            room_type='agent',
            is_active=False,
            is_test_room=False,
        )
        self.station_test = SupportRoom.objects.create(
            name='Test Support 1',
            room_type='all',
            is_active=False,
            is_test_room=True,
        )

    def test_permissions(self):
        # Unauthenticated -> 401
        self.assertEqual(self.client.post('/api/support-rooms/join-all/').status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.client.get('/api/support-rooms/summary/').status_code, status.HTTP_401_UNAUTHORIZED)

        # Player & agent -> 403
        for non_staff in (self.player1, self.agent1):
            self.client.force_authenticate(user=non_staff)
            self.assertEqual(self.client.post('/api/support-rooms/join-all/').status_code, status.HTTP_403_FORBIDDEN)
            self.assertEqual(self.client.post('/api/support-rooms/leave-all/').status_code, status.HTTP_403_FORBIDDEN)
            self.assertEqual(self.client.post('/api/support-rooms/heartbeat/').status_code, status.HTTP_403_FORBIDDEN)
            self.assertEqual(self.client.get('/api/support-rooms/summary/').status_code, status.HTTP_403_FORBIDDEN)
            self.assertEqual(
                self.client.post(f'/api/support-rooms/{self.station_player.id}/take-over/').status_code,
                status.HTTP_403_FORBIDDEN,
            )

    def test_join_all_scope_leave_all_heartbeat_and_double_claim(self):
        # staff2 claims agent station first
        self.client.force_authenticate(user=self.staff2)
        enter_res = self.client.post(f'/api/support-rooms/{self.station_agent.id}/enter/')
        self.assertEqual(enter_res.status_code, status.HTTP_200_OK)

        # staff1 trying to enter occupied station gets 400
        self.client.force_authenticate(user=self.staff1)
        race_res = self.client.post(f'/api/support-rooms/{self.station_agent.id}/enter/')
        self.assertEqual(race_res.status_code, status.HTTP_400_BAD_REQUEST)

        # staff1 join-all claims only free non-test stations (station_player), skips station_agent, ignores station_test
        join_res = self.client.post('/api/support-rooms/join-all/', {}, format='json')
        self.assertEqual(join_res.status_code, status.HTTP_200_OK)
        self.assertEqual([s['id'] for s in join_res.data['joined']], [self.station_player.id])
        self.assertEqual(len(join_res.data['skipped']), 1)
        self.assertEqual(join_res.data['skipped'][0]['id'], self.station_agent.id)

        # Heartbeat updates only staff1's held station
        old_ts = timezone.now() - timedelta(minutes=2)
        SupportRoom.objects.filter(pk=self.station_player.id).update(staff_last_seen=old_ts)
        SupportRoom.objects.filter(pk=self.station_agent.id).update(staff_last_seen=old_ts)

        hb = self.client.post('/api/support-rooms/heartbeat/')
        self.assertEqual(hb.status_code, status.HTTP_200_OK)
        self.assertEqual(hb.data['stations'], [self.station_player.id])
        self.station_player.refresh_from_db()
        self.station_agent.refresh_from_db()
        self.assertGreater(self.station_player.staff_last_seen, old_ts)
        self.assertEqual(self.station_agent.staff_last_seen, old_ts)

        # Open chat assigned to staff1 gets unassigned on leave-all
        chat_room = Room.objects.create(
            room_type='support',
            client=self.player1,
            queue=self.station_player,
            current_handler=self.staff1,
            status='OPEN',
            is_test_room=False,
        )
        leave_res = self.client.post('/api/support-rooms/leave-all/')
        self.assertEqual(leave_res.status_code, status.HTTP_200_OK)
        self.assertEqual(leave_res.data['left'], [self.station_player.id])
        chat_room.refresh_from_db()
        self.assertIsNone(chat_room.current_handler_id)

    def test_stale_auto_release_and_take_over(self):
        # staff2 enters player station
        self.client.force_authenticate(user=self.staff2)
        self.client.post(f'/api/support-rooms/{self.station_player.id}/enter/')
        chat_room = Room.objects.create(
            room_type='support',
            client=self.player1,
            queue=self.station_player,
            current_handler=self.staff2,
            status='OPEN',
            is_test_room=False,
        )

        # Active station cannot be taken over
        self.client.force_authenticate(user=self.staff1)
        refused = self.client.post(f'/api/support-rooms/{self.station_player.id}/take-over/')
        self.assertEqual(refused.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('still active', refused.data['error'].lower())

        # Make station inactive (5 mins > 3 mins, < 10 mins) -> take-over succeeds
        SupportRoom.objects.filter(pk=self.station_player.id).update(
            staff_last_seen=timezone.now() - timedelta(minutes=5)
        )
        taken = self.client.post(f'/api/support-rooms/{self.station_player.id}/take-over/')
        self.assertEqual(taken.status_code, status.HTTP_200_OK)
        self.assertEqual(taken.data['staff']['id'], self.staff1.id)
        chat_room.refresh_from_db()
        self.assertIsNone(chat_room.current_handler_id)

        # Make station stale (15 mins > 10 mins) -> management command & lazy release clear it
        SupportRoom.objects.filter(pk=self.station_player.id).update(
            staff_last_seen=timezone.now() - timedelta(minutes=15)
        )
        call_command('release_stale_stations')
        self.station_player.refresh_from_db()
        self.assertIsNone(self.station_player.staff_id)
        self.assertFalse(self.station_player.is_active)

    def test_enter_adopts_unrouted_chats_and_serializer_stats_and_summary(self):
        # Unrouted player chat with a message
        unrouted_player_chat = Room.objects.create(
            room_type='support',
            client=self.player1,
            queue=None,
            status='OPEN',
            is_test_room=False,
        )
        msg1 = Message.objects.create(room=unrouted_player_chat, sender=self.player1, content='Hello help!')
        old_msg_ts = timezone.now() - timedelta(minutes=9)
        Message.objects.filter(pk=msg1.pk).update(timestamp=old_msg_ts)

        # Unrouted agent chat (should NOT be adopted by player station)
        unrouted_agent_chat = Room.objects.create(
            room_type='support',
            client=self.agent1,
            queue=None,
            status='OPEN',
            is_test_room=False,
        )
        Message.objects.create(room=unrouted_agent_chat, sender=self.agent1, content='Agent question')

        # Active station with its own chat (must NOT be stolen)
        self.client.force_authenticate(user=self.staff2)
        self.client.post(f'/api/support-rooms/{self.station_agent.id}/enter/')
        other_active_chat = Room.objects.create(
            room_type='support',
            client=self.player2,
            queue=self.station_agent,
            status='OPEN',
            is_test_room=False,
        )

        # Summary before staff1 enters player station
        self.client.force_authenticate(user=self.staff1)
        summary_before = self.client.get('/api/support-rooms/summary/')
        self.assertEqual(summary_before.status_code, status.HTTP_200_OK)
        self.assertEqual(summary_before.data['unrouted_count'], 1)  # only unrouted_player_chat (agent chat got adopted by staff2? no, staff2 entered agent station so agent chat adopted!)

        # staff1 enters player station -> adopts unrouted_player_chat, leaves other_active_chat untouched
        self.client.post(f'/api/support-rooms/{self.station_player.id}/enter/')
        unrouted_player_chat.refresh_from_db()
        other_active_chat.refresh_from_db()
        self.assertEqual(unrouted_player_chat.queue_id, self.station_player.id)
        self.assertEqual(other_active_chat.queue_id, self.station_agent.id)

        # Check station serializer stats
        stations_res = self.client.get('/api/support-rooms/')
        self.assertEqual(stations_res.status_code, status.HTTP_200_OK)
        player_station_data = next(s for s in stations_res.data if s['id'] == self.station_player.id)
        self.assertEqual(player_station_data['open_chats'], 1)
        self.assertEqual(player_station_data['waiting_chats'], 1)
        self.assertEqual(player_station_data['unread'], 1)
        self.assertIsNotNone(player_station_data['oldest_waiting_at'])

        # Check staff room list awaiting_reply & waiting_since & sort=waiting
        rooms_res = self.client.get('/api/rooms/?sort=waiting')
        self.assertEqual(rooms_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(rooms_res.data), 1)
        self.assertTrue(rooms_res.data[0]['awaiting_reply'])
        self.assertIsNotNone(rooms_res.data[0]['waiting_since'])

    def test_chat_with_no_messages_is_not_waiting(self):
        self.client.force_authenticate(user=self.staff1)
        self.client.post(f'/api/support-rooms/{self.station_player.id}/enter/')
        asked = Room.objects.create(
            room_type='support', client=self.player1, queue=self.station_player,
            status='OPEN', is_test_room=False,
        )
        Message.objects.create(room=asked, sender=self.player1, content='Hello help!')
        Room.objects.create(
            room_type='support', client=self.player2, queue=self.station_player,
            status='OPEN', is_test_room=False,
        )

        stations_res = self.client.get('/api/support-rooms/')
        station = next(s for s in stations_res.data if s['id'] == self.station_player.id)
        self.assertEqual(station['open_chats'], 2)
        self.assertEqual(station['waiting_chats'], 1)

        summary = self.client.get('/api/support-rooms/summary/')
        rooms_res = self.client.get('/api/rooms/')
        listed_waiting = sum(1 for r in rooms_res.data if r['awaiting_reply'])
        self.assertEqual(summary.data['waiting_total'], 1)
        self.assertEqual(listed_waiting, 1)
