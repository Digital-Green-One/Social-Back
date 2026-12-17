from django.urls import include, path

urlpatterns = [
    path('direct/', include('apps.fintech.direct.urls')),
]
