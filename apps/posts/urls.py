from django.urls import path
from rest_framework.routers import SimpleRouter

from . import views
from .reports import ReportCommentView

router = SimpleRouter()
router.register('posts', views.PostViewSet, basename='post')

urlpatterns = router.urls
comment_urlpatterns = [
    path('comments/<int:pk>/', views.CommentDetailView.as_view()),
    path('comments/<int:pk>/like/', views.CommentLikeView.as_view()),
    path('comments/<int:pk>/report/', ReportCommentView.as_view()),
]
