from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from chat.models import Message, Room, SupportRoom

User = get_user_model()


def _user(name, user_type):
    return User.objects.create_user(
        username=name,
        email=f'{name}@example.com',
        password='Password123!',
        user_type=user_type,
    )


@patch('notifications.signals.MessageDispatcher.dispatch_async')
class MessageRecipientTests(TestCase):
    def setUp(self):
        self.player = _user('push_player', 'player')
        self.staff1 = _user('push_staff_1', 'staff')
        self.staff2 = _user('push_staff_2', 'staff')
        self.station = SupportRoom.objects.create(name='Players', room_type='player')
        self.room = Room.objects.create(
            room_type='support', client=self.player, queue=self.station, status='OPEN',
        )

    def _recipients(self, dispatch, sender):
        dispatch.reset_mock()
        Message.objects.create(room=self.room, sender=sender, content='Hello')
        return sorted(call.args[1].username for call in dispatch.call_args_list)

    def test_player_message_reaches_all_staff_when_nobody_is_on_it(self, dispatch):
        self.assertEqual(
            self._recipients(dispatch, self.player),
            ['push_staff_1', 'push_staff_2'],
        )

    def test_player_message_reaches_only_the_station_staff(self, dispatch):
        self.station.staff = self.staff1
        self.station.save()

        self.assertEqual(self._recipients(dispatch, self.player), ['push_staff_1'])

    def test_player_message_reaches_the_handler(self, dispatch):
        self.room.current_handler = self.staff2
        self.room.save()

        self.assertEqual(self._recipients(dispatch, self.player), ['push_staff_2'])

    def test_staff_reply_reaches_the_player(self, dispatch):
        self.assertEqual(self._recipients(dispatch, self.staff1), ['push_player'])
