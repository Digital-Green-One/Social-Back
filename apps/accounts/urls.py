from django.urls import path

from apps.friends.views import UserFriendsView
from apps.posts.reports import ReportUserView
from apps.posts.views import UserPostsView

from . import views

urlpatterns = [
    path('me/', views.MeView.as_view()),
    path('me/export/', views.AccountExportView.as_view()),
    path('me/seller-check/', views.SellerCheckView.as_view()),
    path('blocked/', views.BlockedListView.as_view()),
    path('', views.UserSearchView.as_view()),
    path('<str:username>/', views.ProfileView.as_view()),
    path('<str:username>/block/', views.BlockView.as_view()),
    path('<str:username>/report/', ReportUserView.as_view()),
    path('<str:username>/posts/', UserPostsView.as_view()),
    path('<str:username>/friends/', UserFriendsView.as_view()),
]

auth_urlpatterns = [
    path('register/', views.RegisterView.as_view()),
    path('login/', views.LoginView.as_view()),
    path('logout/', views.LogoutView.as_view()),
    path('password/', views.PasswordChangeView.as_view()),
    path('verify-email/', views.VerifyEmailView.as_view()),
    path('verify-email/resend/', views.ResendVerificationView.as_view()),
    path('unsubscribe/', views.UnsubscribeView.as_view()),
    path('password-reset/', views.PasswordResetRequestView.as_view()),
    path('password-reset/confirm/', views.PasswordResetConfirmView.as_view()),
]
