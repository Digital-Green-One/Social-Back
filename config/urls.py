from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.static import serve
from rest_framework_simplejwt.views import TokenRefreshView

from apps.accounts.urls import auth_urlpatterns
from apps.core.observability import health
from apps.core import public
from apps.friends.views import FollowersView, FollowingView, FollowView
from apps.core.views import SearchView
from apps.posts.urls import comment_urlpatterns
from apps.reviews.views import MyReviewView, SellerReviewsView

urlpatterns = [
    path('api/health/', health),
    path('admin/', admin.site.urls),
    path('api/public/posts/<int:pk>/', public.PublicPostView.as_view()),
    path('api/public/listings/', public.PublicListingsView.as_view()),
    path('api/public/listings/<int:pk>/', public.PublicListingView.as_view()),
    path('api/public/tasks/', public.PublicTasksView.as_view()),
    path('api/public/tasks/<int:pk>/', public.PublicTaskView.as_view()),
    path('api/public/jobs/', public.PublicJobsView.as_view()),
    path('api/public/jobs/<int:pk>/', public.PublicJobView.as_view()),
    path('api/public/options/', public.PublicOptionsView.as_view()),
    path('api/public/sitemap/', public.PublicSitemapView.as_view()),
    path('api/public/users/<str:username>/', public.PublicProfileView.as_view()),
    path('api/auth/', include(auth_urlpatterns)),
    path('api/auth/refresh/', TokenRefreshView.as_view()),
    path('api/users/<str:username>/reviews/', SellerReviewsView.as_view()),
    path('api/users/<str:username>/reviews/mine/', MyReviewView.as_view()),
    path('api/users/<str:username>/follow/', FollowView.as_view()),
    path('api/users/<str:username>/followers/', FollowersView.as_view()),
    path('api/users/<str:username>/following/', FollowingView.as_view()),
    path('api/users/', include('apps.accounts.urls')),
    path('api/friends/', include('apps.friends.urls')),
    path('api/', include('apps.posts.urls')),
    path('api/', include(comment_urlpatterns)),
    path('api/', include('apps.communities.urls')),
    path('api/marketplace/', include('apps.marketplace.urls')),
    path('api/credits/', include('apps.credits.urls')),
    path('api/fintech/', include('apps.fintech.urls')),
    path('api/stories/', include('apps.stories.urls')),
    path('api/chat/', include('apps.chat.urls')),
    path('api/notifications/', include('apps.notifications.urls')),
    path('api/search/', SearchView.as_view()),
    path('api/admin/', include('apps.moderation.urls')),
]
# Uploads: served by Django in dev (or when SERVE_MEDIA=true); behind nginx/object storage at scale.
if settings.SERVE_MEDIA:
    urlpatterns += [re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT})]
