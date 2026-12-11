from django.utils import timezone
from .models import UserPresence, MessageDelivery, PushToken, Notification
from .fcm import send_push_notification
from chat.models import Message
import logging
import threading
from django.db import close_old_connections

logger = logging.getLogger(__name__)

class MessageDispatcher:
    """
    Core Logic for routing messages based on User Presence.
    """
    
    @staticmethod
    def dispatch_async(message, target_user):
        """
        Non-blocking entry point. Offloads dispatch logic to a background thread.
        Crucial for preventing synchronous FCM HTTP requests from blocking the 
        Django Channels WebSocket threadpool or database `post_save` signals.
        """
        def _thread_target(msg, tgt):
            try:
                MessageDispatcher.dispatch(msg, tgt)
            finally:
                # Essential: Release the database connection back to the pool 
                # before the thread dies to prevent connection leaking.
                close_old_connections()

        thread = threading.Thread(
            target=_thread_target,
            args=(message, target_user),
            daemon=True
        )
        thread.start()

    @staticmethod
    def dispatch(message, target_user):
        """
        Main entry point. Decide how to deliver the message to target_user.
        """
        # 1. Check Presence
        try:
            presence = target_user.presence
            status = presence.status
            # Check if last_seen is recent (e.g., within 60 seconds) even if status is ONLINE
            # to detect unclean disconnects.
            time_since_seen = (timezone.now() - presence.last_seen).total_seconds()
            if status == 'ONLINE' and time_since_seen > 60:
                # Downgrade to IDLE or OFFLINE
                status = 'IDLE' # or OFFLINE
                # Update DB? Maybe better to just treat as IDLE for delivery
                
        except UserPresence.DoesNotExist:
            status = 'OFFLINE'

        logger.info(f"Dispatching msg {message.id} to {target_user.username} (Status: {status})")

        # 2. Delivery Logic
        # IF ONLINE → WebSocket only (Already handled by Consumers usually, but we should verify/log)
        # IF IDLE → WebSocket + Silent Push (or regular Push if very idle)
        # IF OFFLINE → Push Notification
        # IF DISCONNECTED → Push It
        
        # We record the PRIMARY attempt
        
        if status == 'ONLINE':
            # Assume WebSocket delivery success, but log it
            MessageDelivery.objects.create(
                message=message,
                user=target_user,
                channel='ws',
                status='delivered' # Optimistic
            )
            # Reliability fallback:
            # presence can be stale for a short window after abrupt app close.
            # Send push as well to avoid missing the first offline message.
            MessageDispatcher._send_push(message, target_user)

        elif status in ['IDLE', 'OFFLINE', 'DISCONNECTED']:
            # Send Push
            MessageDispatcher._send_push(message, target_user)
            
            # Record WS failure/skip
            MessageDelivery.objects.create(
                message=message,
                user=target_user,
                channel='ws',
                status='failed',
                error_message=f"User is {status}"
            )
            
    
    @staticmethod
    def _send_push(message, user):
        """
        Send Push Notification via FCM.
        """
        tokens = PushToken.objects.filter(user=user, is_active=True).values_list('fcm_token', flat=True)
        token_list = list(tokens)
        
        if not token_list:
            logger.info(f"No push tokens for {user.username}. Push aborted.")
            return

        # Prepare payload
        sender_name = "Hi-Rollin" if message.sender.user_type == 'staff' else message.sender.username
        title = f"New message from {sender_name}"
        body = (message.content or '')[:100] or 'Sent an attachment'
        link = f"/chat?room_id={message.room.id}" # Deep link
        
        # Create In-App Notification record
        Notification.objects.create(
            user=user,
            title=title,
            body=body,
            link=link
        )

        # Create Delivery Record
        delivery = MessageDelivery.objects.create(
            message=message,
            user=user,
            channel='push',
            status='sent'
        )

        try:
            success_count = send_push_notification(token_list, title, body, link)
            if success_count > 0:
                delivery.status = 'delivered'
                delivery.save()
            else:
                delivery.status = 'failed'
                delivery.error_message = "FCM returned 0 success"
                delivery.save()
                
        except Exception as e:
            delivery.status = 'failed'
            delivery.error_message = str(e)
            delivery.save()


