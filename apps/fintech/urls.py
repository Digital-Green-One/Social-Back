from django.urls import include, path

from . import views as v

urlpatterns = [
    path('direct/', include('apps.fintech.direct.urls')),
    path('', v.WalletView.as_view()),
    path('topups/', v.TopUpCreateView.as_view()),
    path('topups/<int:pk>/', v.TopUpDetailView.as_view()),
    path('topups/<int:pk>/cancel/', v.TopUpCancelView.as_view()),
    path('topups/<int:pk>/practice/', v.PracticePayView.as_view()),
    path('profile/', v.ProfileView.as_view()),
    path('listings/<int:post_id>/', v.ListingBuyView.as_view()),
    path('listings/<int:post_id>/buy/', v.ListingBuyView.as_view()),
    path('orders/', v.OrderListView.as_view()),
    path('orders/<int:pk>/', v.OrderDetailView.as_view()),
    path('orders/<int:pk>/<str:action>/', v.OrderActionView.as_view()),
    path('webhooks/<str:provider>/', v.webhook),
    path('admin/disputes/', v.StaffDisputesView.as_view()),
    path('admin/orders/<int:pk>/resolve/', v.StaffResolveView.as_view()),
    path('admin/summary/', v.StaffSummaryView.as_view()),
]
