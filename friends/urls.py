from django.urls import path

from . import views

urlpatterns = [
    path('', views.MyFriendsView.as_view()),
    path('requests/', views.RequestListCreateView.as_view()),
    path('requests/<int:pk>/', views.RequestDetailView.as_view()),
    path('requests/<int:pk>/accept/', views.RequestAcceptView.as_view()),
    path('requests/<int:pk>/decline/', views.RequestDeclineView.as_view()),
    path('suggestions/', views.SuggestionsView.as_view()),
    path('<int:user_id>/', views.UnfriendView.as_view()),
]
