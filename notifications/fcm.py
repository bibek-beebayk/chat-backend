import firebase_admin
from firebase_admin import messaging, credentials
from django.conf import settings
import json
import logging
import os
from urllib.parse import parse_qs, urlsplit

logger = logging.getLogger(__name__)

_is_initialized = False

# Must match the channel the Android app creates in MainActivity.
ANDROID_CHANNEL_ID = 'chat_messages_v2'

def _service_account():
    """
    The key from the FIREBASE_SERVICE_ACCOUNT_JSON environment variable, so it
    can stay out of git. Falls back to serviceAccountKey.json.
    """
    key = os.environ.get('FIREBASE_SERVICE_ACCOUNT_JSON', '').strip()
    if key:
        return json.loads(key)
    return str(settings.BASE_DIR / 'serviceAccountKey.json')

def initialize_firebase():
    global _is_initialized
    if _is_initialized:
        return

    try:
        if not firebase_admin._apps:
             cred = credentials.Certificate(_service_account())
             firebase_admin.initialize_app(cred)
             _is_initialized = True
        else:
             _is_initialized = True
             
    except Exception as e:
        logger.warning(f"Failed to initialize Firebase Admin: {e}")

def send_push_notification(user_tokens, title, body, link=None):
    """
    Send push notification to a list of tokens.
    """
    initialize_firebase()
    
    if not _is_initialized:
        logger.error("Firebase not initialized, cannot send push")
        return 0

    valid_tokens = []
    messages = []
    
    # Notification links point at the frontend for the current environment
    base_url = settings.MAIN_WEBSITE_URL.rstrip('/')

    for token in user_tokens:
        # Construct absolute URL
        relative_link = link or '/'
        if not relative_link.startswith('http'):
             full_link = f"{base_url}{relative_link}" if relative_link.startswith('/') else f"{base_url}/{relative_link}"
        else:
             full_link = relative_link

        data = {
            'link': full_link,
            'title': title,
            'body': body,
            'icon': '/logo.png'
        }
        # The mobile app opens a chat from room_id rather than parsing the link
        room_id = parse_qs(urlsplit(full_link).query).get('room_id')
        if room_id:
            data['room_id'] = room_id[0]

        # Send both Notification and Data for maximum compatibility
        message = messaging.Message(
            notification=messaging.Notification(
                title=title,
                body=body,
            ),
            # High priority wakes a sleeping phone; the channel plays the sound.
            android=messaging.AndroidConfig(
                priority='high',
                notification=messaging.AndroidNotification(
                    channel_id=ANDROID_CHANNEL_ID,
                ),
            ),
            webpush=messaging.WebpushConfig(
                fcm_options=messaging.WebpushFCMOptions(
                    link=full_link
                ),
                notification=messaging.WebpushNotification(
                    icon='/logo.png'
                )
            ),
            token=token,
            data=data
        )
        messages.append(message)

    if not messages:
        return 0

    try:
        # Batch send
        batch_response = messaging.send_each(messages)
        logger.info(f"FCM Send Result: {batch_response.success_count} success, {batch_response.failure_count} failures")
        if batch_response.failure_count > 0:
             for idx, resp in enumerate(batch_response.responses):
                 if not resp.success:
                     logger.warning(f"FCM Failure {idx}: {resp.exception}")
        return batch_response.success_count
    except Exception as e:
        logger.error(f"Error sending FCM messages: {e}")
        return 0
