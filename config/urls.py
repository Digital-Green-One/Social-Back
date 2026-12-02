from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from rest_framework_simplejwt.views import TokenRefreshView

from apps.accounts.urls import auth_urlpatterns
from apps.core.views import SearchView
from apps.posts.urls import comment_urlpatterns

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/auth/', include(auth_urlpatterns)),
    path('api/auth/refresh/', TokenRefreshView.as_view()),
    path('api/users/', include('apps.accounts.urls')),
    path('api/friends/', include('apps.friends.urls')),
    path('api/', include('apps.posts.urls')),
    path('api/', include(comment_urlpatterns)),
    path('api/', include('apps.communities.urls')),
    path('api/marketplace/', include('apps.marketplace.urls')),
    path('api/stories/', include('apps.stories.urls')),
    path('api/chat/', include('apps.chat.urls')),
    path('api/notifications/', include('apps.notifications.urls')),
    path('api/search/', SearchView.as_view()),
]
# Dev only: in production serve MEDIA_ROOT from nginx/object storage.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
