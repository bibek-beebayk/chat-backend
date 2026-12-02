from django.contrib import admin
from django.db.models import Count
from django.utils import timezone
from .models import Announcement, AnnouncementRead


@admin.register(Announcement)
class AnnouncementAdmin(admin.ModelAdmin):
    list_display = (
        'title',
        'status_display',
        'category',
        'audience',
        'priority',
        'is_pinned',
        'is_published',
        'published_at',
        'expires_at',
        'read_count_display',
        'updated_at',
    )
    list_filter = ('category', 'audience', 'priority', 'is_pinned', 'is_published', 'notify_on_publish')
    search_fields = ('title', 'summary', 'content')
    readonly_fields = ('status_display', 'read_count_display', 'notified_at', 'created_at', 'updated_at')
    date_hierarchy = 'published_at'
    actions = ('publish_announcements', 'unpublish_announcements', 'pin_announcements', 'unpin_announcements')
    fieldsets = (
        ('Content', {
            'fields': ('title', 'summary', 'content', 'cover_image'),
        }),
        ('Publishing', {
            'fields': (
                'status_display',
                'category',
                'audience',
                'priority',
                'is_pinned',
                'is_published',
                'published_at',
                'expires_at',
                'notify_on_publish',
                'notified_at',
                'read_count_display',
                'created_by',
            ),
        }),
        ('Timestamps', {
            'fields': ('created_at', 'updated_at'),
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_read_count=Count('reads', distinct=True))

    @admin.display(description='Status')
    def status_display(self, obj):
        return obj.computed_status()

    @admin.display(description='Reads', ordering='_read_count')
    def read_count_display(self, obj):
        if hasattr(obj, '_read_count'):
            return obj._read_count
        return obj.reads.count()

    def save_model(self, request, obj, form, change):
        if obj.created_by_id is None:
            obj.created_by = request.user
        if obj.is_published and obj.published_at is None:
            obj.published_at = timezone.now()
        super().save_model(request, obj, form, change)

    @admin.action(description='Publish selected announcements')
    def publish_announcements(self, request, queryset):
        queryset.update(is_published=True, published_at=timezone.now())

    @admin.action(description='Unpublish selected announcements')
    def unpublish_announcements(self, request, queryset):
        queryset.update(is_published=False)

    @admin.action(description='Pin selected announcements')
    def pin_announcements(self, request, queryset):
        queryset.update(is_pinned=True)

    @admin.action(description='Unpin selected announcements')
    def unpin_announcements(self, request, queryset):
        queryset.update(is_pinned=False)


@admin.register(AnnouncementRead)
class AnnouncementReadAdmin(admin.ModelAdmin):
    list_display = ('announcement', 'user', 'read_at')
    list_filter = ('read_at',)
    search_fields = ('announcement__title', 'user__username')
    readonly_fields = ('read_at',)
