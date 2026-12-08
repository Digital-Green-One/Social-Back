from django.urls import path

from . import views as v

urlpatterns = [
    path('', v.WalletView.as_view()),
    path('topups/', v.TopUpCreateView.as_view()),
    path('topups/<int:pk>/', v.TopUpDetailView.as_view()),
    path('topups/<int:pk>/cancel/', v.TopUpCancelView.as_view()),
    path('topups/<int:pk>/practice/', v.PracticePayView.as_view()),
    path('admin/summary/', v.StaffSummaryView.as_view()),
]
