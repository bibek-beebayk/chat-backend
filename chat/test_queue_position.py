from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from chat.models import Room, SupportRoom
from chat.serializers import RoomSerializer

User = get_user_model()


class RoomQueuePositionTests(TestCase):
    def setUp(self):
        self.queue_a = SupportRoom.objects.create(name='Players A', room_type='player', is_active=True)
        self.queue_b = SupportRoom.objects.create(name='Players B', room_type='player', is_active=True)
        self.staff = User.objects.create_user(username='staff_q', email='staff_q@test.com', password='pw', user_type='staff')
        self.p1 = User.objects.create_user(username='p1_q', email='p1_q@test.com', password='pw', user_type='player')
        self.p2 = User.objects.create_user(username='p2_q', email='p2_q@test.com', password='pw', user_type='player')
        self.p3 = User.objects.create_user(username='p3_q', email='p3_q@test.com', password='pw', user_type='player')
        self.p4 = User.objects.create_user(username='p4_q', email='p4_q@test.com', password='pw', user_type='player')

    def test_queue_position_for_waiting_handled_closed_and_other_queue(self):
        base = timezone.now() - timedelta(minutes=20)
        r1 = Room.objects.create(name='r1', room_type='support', client=self.p1, queue=self.queue_a, status='OPEN')
        r2 = Room.objects.create(name='r2', room_type='support', client=self.p2, queue=self.queue_a, status='OPEN')
        r_handled = Room.objects.create(
            name='r_handled', room_type='support', client=self.p3, queue=self.queue_a, status='OPEN', current_handler=self.staff
        )
        r_closed = Room.objects.create(name='r_closed', room_type='support', client=self.p4, queue=self.queue_a, status='CLOSED')
        r_other_q = Room.objects.create(name='r_other', room_type='support', client=self.p4, queue=self.queue_b, status='OPEN')
        r_group = Room.objects.create(name='g1', room_type='group', status='OPEN')

        Room.objects.filter(id=r1.id).update(created_at=base)
        Room.objects.filter(id=r2.id).update(created_at=base + timedelta(minutes=5))
        Room.objects.filter(id=r_handled.id).update(created_at=base - timedelta(minutes=5))
        Room.objects.filter(id=r_closed.id).update(created_at=base - timedelta(minutes=10))
        r1.refresh_from_db()
        r2.refresh_from_db()
        r_handled.refresh_from_db()
        r_closed.refresh_from_db()

        self.assertEqual(RoomSerializer(r1).data['queue_position'], 1)
        self.assertEqual(RoomSerializer(r2).data['queue_position'], 2)
        self.assertIsNone(RoomSerializer(r_handled).data['queue_position'])
        self.assertIsNone(RoomSerializer(r_closed).data['queue_position'])
        self.assertEqual(RoomSerializer(r_other_q).data['queue_position'], 1)
        self.assertIsNone(RoomSerializer(r_group).data['queue_position'])

    def test_room_list_endpoint_returns_queue_position(self):
        base = timezone.now() - timedelta(minutes=10)
        r1 = Room.objects.create(name='s1', room_type='support', client=self.p1, queue=self.queue_a, status='OPEN')
        r2 = Room.objects.create(name='s2', room_type='support', client=self.p2, queue=self.queue_a, status='OPEN')
        Room.objects.filter(id=r1.id).update(created_at=base)
        Room.objects.filter(id=r2.id).update(created_at=base + timedelta(minutes=2))

        client = APIClient()
        client.force_authenticate(user=self.p2)
        resp = client.get('/api/rooms/')
        self.assertEqual(resp.status_code, 200)
        support_payload = next((r for r in resp.data if r['id'] == r2.id), None)
        self.assertIsNotNone(support_payload)
        self.assertEqual(support_payload['queue_position'], 2)
