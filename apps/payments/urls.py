from django.urls import path

from . import views as v

urlpatterns = [
    path('seller/', v.SellerProfileView.as_view()),
    path('seller/sms/', v.SellerSmsView.as_view()),
    path('webhook/', v.webhook),
    path('listings/<int:post_id>/', v.ListingPaymentsView.as_view()),
    path('listings/<int:post_id>/checkout/', v.CheckoutView.as_view()),
    path('<int:pk>/', v.PaymentDetailView.as_view()),
    path('<int:pk>/claim/', v.ClaimView.as_view()),
    path('<int:pk>/confirm/', v.ConfirmView.as_view()),
]
