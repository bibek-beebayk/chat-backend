from django.urls import path
from . import views


urlpatterns = [
    path('', views.game_list_view, name='games-list'),
    path('paid/', views.paid_game_list_view, name='games-paid-list'),
    path('stats/', views.player_stats_view, name='games-player-stats'),
    path('<slug:slug>/recent-wins/', views.recent_wins_view, name='games-recent-wins'),
]
