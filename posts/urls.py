from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import PostViewSet
from .staff_views import staff_posts_list_view, staff_post_action_view

router = DefaultRouter()
router.register(r'', PostViewSet, basename='post')

urlpatterns = [
    path('staff/', staff_posts_list_view, name='staff-posts-list'),
    path('<int:post_id>/staff-action/', staff_post_action_view, name='staff-post-action'),
    path('', include(router.urls)),
]
