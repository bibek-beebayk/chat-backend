import re
from html import unescape

from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from rest_framework import permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from analytics.audit import log_staff_action
from analytics.models import StaffAuditLog
from rewards.views import _build_user_avatar_url, _parse_int_param
from .models import Post


TAG_RE = re.compile(r'<[^>]+>')


def _is_staff_user(user):
    return bool(user and user.is_authenticated and getattr(user, 'user_type', None) == 'staff')


def _strip_excerpt(title, content, limit=200):
    raw = f'{title} {content}'.strip() if title else (content or '')
    text = unescape(TAG_RE.sub(' ', raw))
    text = re.sub(r'\s+', ' ', text).strip()
    if len(text) > limit:
        return f'{text[:limit].rstrip()}…'
    return text


@api_view(['GET'])
@permission_classes([permissions.IsAuthenticated])
def staff_posts_list_view(request):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff users can moderate posts.'}, status=status.HTTP_403_FORBIDDEN)

    tab = (request.query_params.get('tab') or 'recent').strip().lower()
    search = (request.query_params.get('search') or '').strip()
    limit = _parse_int_param(request.query_params.get('limit'), default=25, minimum=1, maximum=100)
    offset = _parse_int_param(request.query_params.get('offset'), default=0, minimum=0)

    counts = {
        'pinned': Post.objects.filter(is_active=True, is_pinned=True).count(),
        'hidden': Post.objects.filter(is_active=False).count(),
    }

    qs = Post.objects.select_related('author').annotate(
        likes_count=Count('likes', distinct=True),
        comments_count=Count('comments', filter=Q(comments__is_active=True), distinct=True),
    )

    if tab == 'pinned':
        qs = qs.filter(is_active=True, is_pinned=True)
    elif tab == 'hidden':
        qs = qs.filter(is_active=False)
    elif tab == 'staff':
        qs = qs.filter(author__user_type='staff')

    if search:
        qs = qs.filter(
            Q(author__username__icontains=search)
            | Q(title__icontains=search)
            | Q(content__icontains=search)
        )

    qs = qs.order_by('-created_at', '-id')
    total = qs.count()
    rows = list(qs[offset : offset + limit])
    next_offset = offset + limit if (offset + limit) < total else None

    return Response({
        'count': total,
        'next_offset': next_offset,
        'counts': counts,
        'results': [
            {
                'id': post.id,
                'author': {
                    'id': post.author_id,
                    'username': post.author.username,
                    'avatar': _build_user_avatar_url(request, post.author),
                    'user_type': post.author.user_type,
                },
                'excerpt': _strip_excerpt(post.title, post.content, limit=200),
                'likes_count': post.likes_count,
                'comments_count': post.comments_count,
                'is_pinned': post.is_pinned,
                'is_active': post.is_active,
                'created_at': post.created_at.isoformat(),
            }
            for post in rows
        ],
    })


@api_view(['POST'])
@permission_classes([permissions.IsAuthenticated])
def staff_post_action_view(request, post_id):
    if not _is_staff_user(request.user):
        return Response({'error': 'Only staff users can moderate posts.'}, status=status.HTTP_403_FORBIDDEN)

    action_name = str(request.data.get('action') or '').strip().lower()
    reason = str(request.data.get('reason') or '').strip()

    if action_name not in {'hide', 'restore', 'pin', 'unpin', 'delete'}:
        return Response({'error': 'Invalid moderation action.'}, status=status.HTTP_400_BAD_REQUEST)

    if action_name in {'hide', 'delete'} and not reason:
        return Response({'error': f'A reason is required to {action_name} a post.'}, status=status.HTTP_400_BAD_REQUEST)

    post = get_object_or_404(Post.objects.select_related('author'), pk=post_id)
    target_label = f'{post.author.username} · Post #{post.id}'

    if action_name == 'hide':
        post.is_active = False
        post.save(update_fields=['is_active', 'updated_at'])
        log_staff_action(
            request,
            StaffAuditLog.ACTION_POST_HIDDEN,
            target_type='post',
            target_id=str(post.id),
            target_label=target_label,
            detail=reason,
        )
        return Response({'id': post.id, 'is_active': False, 'is_pinned': post.is_pinned})

    if action_name == 'restore':
        post.is_active = True
        post.save(update_fields=['is_active', 'updated_at'])
        log_staff_action(
            request,
            StaffAuditLog.ACTION_POST_RESTORED,
            target_type='post',
            target_id=str(post.id),
            target_label=target_label,
            detail=reason or 'Restored to feed',
        )
        return Response({'id': post.id, 'is_active': True, 'is_pinned': post.is_pinned})

    if action_name == 'pin':
        post.is_pinned = True
        post.save(update_fields=['is_pinned', 'updated_at'])
        log_staff_action(
            request,
            StaffAuditLog.ACTION_POST_PINNED,
            target_type='post',
            target_id=str(post.id),
            target_label=target_label,
            detail=reason or 'Pinned post',
        )
        return Response({'id': post.id, 'is_active': post.is_active, 'is_pinned': True})

    if action_name == 'unpin':
        post.is_pinned = False
        post.save(update_fields=['is_pinned', 'updated_at'])
        log_staff_action(
            request,
            StaffAuditLog.ACTION_POST_UNPINNED,
            target_type='post',
            target_id=str(post.id),
            target_label=target_label,
            detail=reason or 'Unpinned post',
        )
        return Response({'id': post.id, 'is_active': post.is_active, 'is_pinned': False})

    # action_name == 'delete': PostViewSet already performs real deletes via ModelViewSet.destroy
    deleted_id = post.id
    post.delete()
    log_staff_action(
        request,
        StaffAuditLog.ACTION_POST_DELETED,
        target_type='post',
        target_id=str(deleted_id),
        target_label=target_label,
        detail=reason,
    )
    return Response({'id': deleted_id, 'deleted': True})
