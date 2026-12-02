from django.urls import path

from . import views

urlpatterns = [
    path('', views.StoryListCreateView.as_view()),
    path('<int:pk>/', views.StoryDetailView.as_view()),
    path('<int:pk>/view/', views.StoryViewMark.as_view()),
]
