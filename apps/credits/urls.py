from django.urls import path

from . import views as v

urlpatterns = [
    path('', v.MyCreditsView.as_view()),
    path('topups/', v.TopUpCreateView.as_view()),
    path('topups/<int:pk>/', v.TopUpDetailView.as_view()),
    path('topups/<int:pk>/claim/', v.TopUpClaimView.as_view()),
    path('listings/<int:post_id>/boost/', v.BoostView.as_view()),
    path('sponsored/', v.SponsoredView.as_view()),
    path('admin/summary/', v.StaffSummaryView.as_view()),
    path('admin/topups/', v.StaffTopUpsView.as_view()),
    path('admin/topups/<int:pk>/confirm/', v.StaffTopUpConfirmView.as_view()),
    path('admin/sms/', v.StaffSmsView.as_view()),
    path('admin/adjust/', v.StaffAdjustView.as_view()),
]
