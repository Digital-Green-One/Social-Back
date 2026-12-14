from django.urls import path

from . import views as v

urlpatterns = [
    path('', v.MyCreditsView.as_view()),
    path('topups/', v.TopUpCreateView.as_view()),
    path('topups/<int:pk>/', v.TopUpDetailView.as_view()),
    path('topups/<int:pk>/claim/', v.TopUpClaimView.as_view()),
    path('topups/<int:pk>/cancel/', v.TopUpCancelView.as_view()),
    path('topups/<int:pk>/practice/', v.PracticePayView.as_view()),
    path('return/<str:ref>/<str:outcome>/', v.gateway_return),
    path('webhooks/<str:provider>/', v.gateway_ipn),
    path('listings/<int:post_id>/boost/', v.BoostView.as_view()),
    path('sponsored/', v.SponsoredView.as_view()),
    path('tasks/sponsored/', v.SponsoredTasksView.as_view()),
    path('tasks/<int:pk>/boost/', v.TaskBoostView.as_view()),
    path('admin/summary/', v.StaffSummaryView.as_view()),
    path('admin/topups/', v.StaffTopUpsView.as_view()),
    path('admin/topups/<int:pk>/confirm/', v.StaffTopUpConfirmView.as_view()),
    path('admin/topups/<int:pk>/refund/', v.StaffTopUpRefundView.as_view()),
    path('admin/topups/<int:pk>/reverse/', v.StaffTopUpReverseView.as_view()),
    path('admin/sms-key/', v.StaffSmsKeyView.as_view()),
    path('admin/sms/', v.StaffSmsView.as_view()),
    path('admin/adjust/', v.StaffAdjustView.as_view()),
]
