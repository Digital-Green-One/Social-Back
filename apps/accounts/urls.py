from django.urls import path

from apps.friends.views import UserFriendsView
from apps.posts.views import UserPostsView

from . import views

urlpatterns = [
    path('me/', views.MeView.as_view()),
    path('', views.UserSearchView.as_view()),
    path('<str:username>/', views.ProfileView.as_view()),
    path('<str:username>/posts/', UserPostsView.as_view()),
    path('<str:username>/friends/', UserFriendsView.as_view()),
]

auth_urlpatterns = [
    path('register/', views.RegisterView.as_view()),
    path('login/', views.LoginView.as_view()),
    path('logout/', views.LogoutView.as_view()),
    path('password/', views.PasswordChangeView.as_view()),
]
