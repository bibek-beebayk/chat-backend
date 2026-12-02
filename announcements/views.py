from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from analytics.audit import log_staff_action
from analytics.models import StaffAuditLog
from .models import Announcement, AnnouncementRead
from .serializers import AnnouncementSerializer
from .services import get_audience_size_map, notify_announcement_audience


class AnnouncementViewSet(viewsets.ModelViewSet):
    serializer_class = AnnouncementSerializer
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def _is_staff_user(self):
        return getattr(self.request.user, 'user_type', None) == 'staff'

    def _annotate_is_read(self, queryset):
        user = getattr(self.request, 'user', None)
        if user and user.is_authenticated:
            read_subquery = AnnouncementRead.objects.filter(
                announcement_id=OuterRef('pk'),
                user_id=user.id,
            )
            return queryset.annotate(_is_read=Exists(read_subquery))
        return queryset

    def _visible_queryset(self):
        user = self.request.user
        user_type = getattr(user, 'user_type', None)
        now = timezone.now()

        audience_filter = Q(audience=Announcement.AUDIENCE_ALL)
        if user_type == 'staff':
            audience_filter |= Q(audience__in=[
                Announcement.AUDIENCE_PLAYERS,
                Announcement.AUDIENCE_AGENTS,
                Announcement.AUDIENCE_STAFF,
            ])
        elif user_type == 'player':
            audience_filter |= Q(audience=Announcement.AUDIENCE_PLAYERS)
        elif user_type == 'agent':
            audience_filter |= Q(audience=Announcement.AUDIENCE_AGENTS)

        qs = (
            Announcement.objects
            .filter(is_published=True)
            .filter(Q(published_at__isnull=True) | Q(published_at__lte=now))
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
            .filter(audience_filter)
            .select_related('created_by')
            .order_by('-is_pinned', '-published_at', '-created_at')
        )
        return self._annotate_is_read(qs)

    def _staff_queryset(self):
        qs = (
            Announcement.objects
            .select_related('created_by')
            .annotate(_read_count=Count('reads', distinct=True))
            .order_by('-is_pinned', '-published_at', '-created_at')
        )
        return self._annotate_is_read(qs)

    def get_queryset(self):
        if self._is_staff_user():
            return self._staff_queryset()
        return self._visible_queryset()

    def get_serializer_context(self):
        context = super().get_serializer_context()
        if self._is_staff_user():
            if not hasattr(self, '_cached_audience_sizes'):
                self._cached_audience_sizes = get_audience_size_map()
            context['audience_sizes'] = self._cached_audience_sizes
            context['is_staff_view'] = True
        return context

    def check_staff_write_permission(self):
        if not self._is_staff_user():
            raise PermissionDenied('Only staff users can manage announcements.')

    def perform_create(self, serializer):
        instance = serializer.save(created_by=self.request.user)
        notify_announcement_audience(instance)

    def perform_update(self, serializer):
        instance = serializer.save()
        notify_announcement_audience(instance)

    def create(self, request, *args, **kwargs):
        self.check_staff_write_permission()
        response = super().create(request, *args, **kwargs)
        if response.status_code < 400 and isinstance(response.data, dict):
            ann_id = response.data.get('id', '')
            title = response.data.get('title') or f'Announcement #{ann_id}'
            action_name = (
                StaffAuditLog.ACTION_ANNOUNCEMENT_PUBLISHED
                if response.data.get('is_published')
                else StaffAuditLog.ACTION_ANNOUNCEMENT_CREATED
            )
            log_staff_action(
                request,
                action_name,
                target_type='announcement',
                target_id=str(ann_id),
                target_label=title,
                detail='Published' if response.data.get('is_published') else 'Draft',
            )
        return response

    def update(self, request, *args, **kwargs):
        self.check_staff_write_permission()
        was_published = self.get_object().is_published
        response = super().update(request, *args, **kwargs)
        if response.status_code < 400 and isinstance(response.data, dict):
            ann_id = response.data.get('id', '')
            title = response.data.get('title') or f'Announcement #{ann_id}'
            is_published = bool(response.data.get('is_published'))
            action_name = (
                StaffAuditLog.ACTION_ANNOUNCEMENT_PUBLISHED
                if (not was_published and is_published)
                else StaffAuditLog.ACTION_ANNOUNCEMENT_UPDATED
            )
            log_staff_action(
                request,
                action_name,
                target_type='announcement',
                target_id=str(ann_id),
                target_label=title,
            )
        return response

    def partial_update(self, request, *args, **kwargs):
        self.check_staff_write_permission()
        was_published = self.get_object().is_published
        response = super().partial_update(request, *args, **kwargs)
        if response.status_code < 400 and isinstance(response.data, dict):
            ann_id = response.data.get('id', '')
            title = response.data.get('title') or f'Announcement #{ann_id}'
            is_published = bool(response.data.get('is_published'))
            action_name = (
                StaffAuditLog.ACTION_ANNOUNCEMENT_PUBLISHED
                if (not was_published and is_published)
                else StaffAuditLog.ACTION_ANNOUNCEMENT_UPDATED
            )
            log_staff_action(
                request,
                action_name,
                target_type='announcement',
                target_id=str(ann_id),
                target_label=title,
            )
        return response

    def destroy(self, request, *args, **kwargs):
        self.check_staff_write_permission()
        obj = self.get_object()
        ann_id, title = str(obj.id), obj.title or f'Announcement #{obj.id}'
        response = super().destroy(request, *args, **kwargs)
        if response.status_code < 400:
            log_staff_action(
                request,
                StaffAuditLog.ACTION_ANNOUNCEMENT_DELETED,
                target_type='announcement',
                target_id=ann_id,
                target_label=title,
            )
        return response

    @action(detail=True, methods=['post'], url_path='read')
    def mark_read(self, request, pk=None):
        announcement = self.get_object()
        AnnouncementRead.objects.get_or_create(
            announcement=announcement,
            user=request.user,
        )
        return Response({'status': 'ok', 'is_read': True}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], url_path='publish')
    def publish(self, request, pk=None):
        self.check_staff_write_permission()
        announcement = self.get_object()
        now = timezone.now()
        announcement.is_published = True
        if announcement.published_at is None or announcement.published_at > now:
            announcement.published_at = now
        announcement.save()
        notify_announcement_audience(announcement)
        log_staff_action(
            request,
            StaffAuditLog.ACTION_ANNOUNCEMENT_PUBLISHED,
            target_type='announcement',
            target_id=str(announcement.id),
            target_label=announcement.title or f'Announcement #{announcement.id}',
            detail='Published now',
        )
        refreshed = self._staff_queryset().get(pk=announcement.pk)
        return Response(self.get_serializer(refreshed).data)

    @action(detail=True, methods=['post'], url_path='unpublish')
    def unpublish(self, request, pk=None):
        self.check_staff_write_permission()
        announcement = self.get_object()
        announcement.is_published = False
        announcement.save(update_fields=['is_published', 'updated_at'])
        log_staff_action(
            request,
            StaffAuditLog.ACTION_ANNOUNCEMENT_UPDATED,
            target_type='announcement',
            target_id=str(announcement.id),
            target_label=announcement.title or f'Announcement #{announcement.id}',
            detail='Unpublished',
        )
        refreshed = self._staff_queryset().get(pk=announcement.pk)
        return Response(self.get_serializer(refreshed).data)

    @action(detail=True, methods=['post'], url_path='duplicate')
    def duplicate(self, request, pk=None):
        self.check_staff_write_permission()
        source = self.get_object()
        base_title = (source.title or 'Untitled').strip()
        suffix = ' (copy)'
        max_base = 220 - len(suffix)
        copy_title = f'{base_title[:max_base]}{suffix}'
        duplicated = Announcement.objects.create(
            title=copy_title,
            summary=source.summary,
            content=source.content,
            cover_image=source.cover_image,
            category=source.category,
            audience=source.audience,
            priority=source.priority,
            is_pinned=False,
            is_published=False,
            published_at=None,
            expires_at=source.expires_at,
            notify_on_publish=source.notify_on_publish,
            notified_at=None,
            created_by=request.user,
        )
        log_staff_action(
            request,
            StaffAuditLog.ACTION_ANNOUNCEMENT_CREATED,
            target_type='announcement',
            target_id=str(duplicated.id),
            target_label=duplicated.title,
            detail=f'Duplicated from #{source.id}',
        )
        refreshed = self._staff_queryset().get(pk=duplicated.pk)
        return Response(self.get_serializer(refreshed).data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'], url_path='pinned')
    def pinned(self, request):
        queryset = self._visible_queryset().filter(is_pinned=True)
        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], url_path='manage')
    def manage(self, request):
        self.check_staff_write_permission()
        queryset = self._staff_queryset()
        now = timezone.now()

        status_param = (request.query_params.get('status') or '').strip().lower()
        if status_param == 'draft':
            queryset = queryset.filter(is_published=False)
        elif status_param == 'scheduled':
            queryset = queryset.filter(is_published=True, published_at__gt=now)
        elif status_param == 'expired':
            queryset = queryset.filter(
                is_published=True,
                expires_at__isnull=False,
                expires_at__lte=now,
            ).filter(Q(published_at__isnull=True) | Q(published_at__lte=now))
        elif status_param == 'live':
            queryset = (
                queryset.filter(is_published=True)
                .filter(Q(published_at__isnull=True) | Q(published_at__lte=now))
                .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
            )

        q_param = (request.query_params.get('q') or '').strip()
        if q_param:
            queryset = queryset.filter(
                Q(title__icontains=q_param) | Q(summary__icontains=q_param)
            )

        category = (request.query_params.get('category') or '').strip()
        if category and category != 'all':
            queryset = queryset.filter(category=category)

        audience = (request.query_params.get('audience') or '').strip()
        if audience and audience != 'all':
            queryset = queryset.filter(audience=audience)

        priority = (request.query_params.get('priority') or '').strip()
        if priority and priority != 'all':
            queryset = queryset.filter(priority=priority)

        serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)
