from django.contrib.auth import get_user_model
from django.db.models.signals import post_save
from django.dispatch import receiver
from chat.models import Message, RoomParticipant
from .dispatcher import MessageDispatcher
import logging

logger = logging.getLogger(__name__)


def _support_staff_for(room, scope_is_test):
    """
    Staff to tell about a client's message: whoever is handling the chat or
    working its station. If that is nobody, every staff member, because a
    station is released soon after its staff member closes the app.
    """
    station_staff = room.queue.staff if room.queue else None
    assigned = [
        user for user in (room.current_handler, station_staff)
        if user and user.is_active and bool(user.is_test_user) == scope_is_test
    ]
    if assigned:
        return assigned
    return list(get_user_model().objects.filter(
        user_type='staff',
        is_active=True,
        is_test_user=scope_is_test,
    ))

@receiver(post_save, sender=Message)
def handle_new_message(sender, instance, created, **kwargs):
    """
    Trigger delivery logic when a new message is created.
    """
    if created:
        logger.info(f"New message {instance.id} created in Room {instance.room.id}")
        
        # Identify targets
        # The message is sent BY instance.sender
        # It should be sent TO all other participants in the room
        # Or specifically the 'recipient' if it's 1-on-1.
        
        # Logic:
        # If Room has client/handler structure:
        # - If Client sent it -> Notify the staff looking after the chat
        # - If Handler sent it -> Notify Client
        
        room = instance.room
        sender_id = instance.sender.id
        scope_is_test = bool(room.is_test_room)
        
        # Get all participants
        # We can use RoomParticipant model or Room fields
        
        targets = []
        
        # Check explicit Room fields first (One-to-One logic)
        if room.client and room.client.id != sender_id and bool(getattr(room.client, 'is_test_user', False)) == scope_is_test:
            targets.append(room.client)
            
        if room.room_type == 'support' and sender_id == room.client_id:
            staff = _support_staff_for(room, scope_is_test)
        else:
            staff = [room.current_handler] if room.current_handler else []
        for user in staff:
            if user.id != sender_id and user not in targets and bool(user.is_test_user) == scope_is_test:
                targets.append(user)
        
        # Also check RoomParticipant for group chats (if any)
        participants = RoomParticipant.objects.filter(
            room=room,
            is_active=True,
            user__is_test_user=scope_is_test,
        ).select_related('user')
        for p in participants:
            if p.user.id != sender_id and p.user not in targets:
                targets.append(p.user)
                
        # Dispatch to each target non-blockingly
        for target in targets:
             MessageDispatcher.dispatch_async(instance, target)
