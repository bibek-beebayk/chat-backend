from rest_framework import serializers
from .models import Announcement
from .services import get_audience_size_map
from accounts.serializers import UserSerializer
from chat_project.content_utils import normalize_signed_media_urls


MAX_PINNED_ANNOUNCEMENTS = 3


class AnnouncementSerializer(serializers.ModelSerializer):
    created_by = UserSerializer(read_only=True)
    content = serializers.CharField(required=False, allow_blank=True)
    cover_image = serializers.ImageField(required=False, allow_null=True)
    category_label = serializers.CharField(source='get_category_display', read_only=True)
    audience_label = serializers.CharField(source='get_audience_display', read_only=True)
    priority_label = serializers.CharField(source='get_priority_display', read_only=True)
    status = serializers.SerializerMethodField()
    read_count = serializers.SerializerMethodField()
    audience_size = serializers.SerializerMethodField()
    is_read = serializers.SerializerMethodField()

    class Meta:
        model = Announcement
        fields = [
            'id',
            'title',
            'summary',
            'content',
            'cover_image',
            'category',
            'category_label',
            'audience',
            'audience_label',
            'priority',
            'priority_label',
            'is_pinned',
            'is_published',
            'published_at',
            'expires_at',
            'notify_on_publish',
            'notified_at',
            'status',
            'read_count',
            'audience_size',
            'is_read',
            'created_by',
            'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id',
            'category_label',
            'audience_label',
            'priority_label',
            'notified_at',
            'status',
            'read_count',
            'audience_size',
            'is_read',
            'created_by',
            'created_at',
            'updated_at',
        ]

    def _is_staff_context(self):
        if self.context.get('is_staff_view'):
            return True
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        return getattr(user, 'user_type', None) == 'staff'

    def get_status(self, obj):
        return obj.computed_status()

    def get_read_count(self, obj):
        if not self._is_staff_context():
            return None
        annotated = getattr(obj, '_read_count', None)
        if annotated is not None:
            return int(annotated)
        return obj.reads.count()

    def get_audience_size(self, obj):
        if not self._is_staff_context():
            return None
        size_map = self.context.get('audience_sizes')
        if size_map is None:
            size_map = get_audience_size_map()
            self.context['audience_sizes'] = size_map
        return int(size_map.get(obj.audience, 0))

    def get_is_read(self, obj):
        annotated = getattr(obj, '_is_read', None)
        if annotated is not None:
            return bool(annotated)
        return False

    def validate(self, attrs):
        is_pinned = attrs.get('is_pinned', self.instance.is_pinned if self.instance else False)
        if is_pinned:
            qs = Announcement.objects.filter(is_pinned=True)
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.count() >= MAX_PINNED_ANNOUNCEMENTS:
                raise serializers.ValidationError({
                    'is_pinned': ['Only 3 announcements can be pinned. Unpin one first.'],
                })

        published_at = attrs.get(
            'published_at',
            self.instance.published_at if self.instance else None,
        )
        expires_at = attrs.get(
            'expires_at',
            self.instance.expires_at if self.instance else None,
        )
        if published_at and expires_at and expires_at <= published_at:
            raise serializers.ValidationError({
                'expires_at': ['Expiry time must be after the publish time.'],
            })

        return attrs

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['content'] = normalize_signed_media_urls(instance.content or '')
        return data
