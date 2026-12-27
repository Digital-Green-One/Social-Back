from django.urls import path

from . import content_views as content, views

urlpatterns = [
    path('stats/', views.StatsView.as_view()),
    path('users/', views.UserListView.as_view()),
    path('users/<int:pk>/', views.UserDetailView.as_view()),
    path('users/<int:pk>/sign-out/', views.UserSignOutView.as_view()),
    path('posts/', views.PostListView.as_view()),
    path('posts/<int:pk>/', views.PostDetailView.as_view()),
    path('posts/<int:pk>/hide/', views.PostHideView.as_view()),
    path('posts/<int:pk>/unhide/', views.PostUnhideView.as_view()),
    path('comments/', views.CommentListView.as_view()),
    path('comments/<int:pk>/', views.CommentDetailView.as_view()),
    path('reports/', views.ReportListView.as_view()),
    path('reports/<int:pk>/resolve/', views.ReportResolveView.as_view()),
    path('groups/', views.GroupListView.as_view()),
    path('groups/<int:pk>/', views.GroupDetailView.as_view()),
    path('seller-checks/', views.SellerCheckListView.as_view()),
    path('seller-checks/<int:pk>/', views.SellerCheckDecideView.as_view()),
    path('tasks/', content.TaskListView.as_view()),
    path('tasks/<int:pk>/cancel/', content.TaskCancelView.as_view()),
    path('jobs/', content.JobListView.as_view()),
    path('reviews/', content.ReviewListView.as_view()),
    path('reviews/<int:pk>/', content.ReviewDetailView.as_view()),
    path('stories/', content.StoryListView.as_view()),
    path('stories/<int:pk>/', content.StoryDetailView.as_view()),
    path('orders/', content.OrderListView.as_view()),
    path('log/', views.LogListView.as_view()),
]
