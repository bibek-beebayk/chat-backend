from django.contrib import admin
from django.utils.html import format_html
from .models import Game


@admin.register(Game)
class GameAdmin(admin.ModelAdmin):
    list_display = ('thumbnail_preview', 'name', 'kind', 'is_active', 'sort_order')
    list_editable = ('sort_order', 'is_active')
    list_filter = ('kind', 'is_active')
    search_fields = ('name', 'slug', 'description')
    prepopulated_fields = {'slug': ('name',)}
    readonly_fields = ('created_at', 'updated_at')
    fieldsets = (
        (None, {'fields': ('name', 'slug', 'kind', 'description', 'thumbnail', 'is_active', 'sort_order')}),
        (
            'Partner download',
            {
                'fields': ('download_url',),
                'description': 'Download URL applies to paid games only.',
            },
        ),
        ('Timestamps', {'fields': ('created_at', 'updated_at')}),
    )

    def thumbnail_preview(self, obj):
        if not obj.thumbnail:
            return '—'
        return format_html('<img src="{}" style="width:40px;height:40px;object-fit:cover;border-radius:6px;" />', obj.thumbnail.url)
    thumbnail_preview.short_description = 'Thumbnail'
