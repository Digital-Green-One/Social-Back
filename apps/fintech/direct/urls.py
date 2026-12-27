from django.urls import path

from . import views as v

urlpatterns = [
    path('seller/', v.SellerView.as_view()),
    path('seller/summary/', v.SummaryView.as_view()),
    path('seller/sales.csv', v.SalesCsvView.as_view()),
    path('seller/sms-key/', v.SmsKeyView.as_view()),
    path('sms-hook/', v.SmsHookView.as_view()),
    path('seller/sms/', v.SellerSmsView.as_view()),
    path('listings/<int:post_id>/', v.ListingView.as_view()),
    path('listings/<int:post_id>/pay/', v.PayView.as_view()),
    path('orders/<int:pk>/', v.OrderDetailView.as_view()),
    path('orders/<int:pk>/claim/', v.ClaimView.as_view()),
    path('orders/<int:pk>/confirm/', v.ConfirmView.as_view()),
    path('orders/<int:pk>/handover/', v.HandoverView.as_view()),
    path('orders/<int:pk>/address/', v.AddressView.as_view()),
    path('orders/<int:pk>/ship/', v.ShipView.as_view()),
    path('orders/<int:pk>/receive/', v.ReceiveView.as_view()),
    path('orders/<int:pk>/receipt/', v.ReceiptView.as_view()),
    path('seller/statement/', v.StatementView.as_view()),
    path('orders/<int:pk>/refund/', v.RefundView.as_view()),
    path('orders/<int:pk>/report/', v.ReportView.as_view()),
    path('admin/reports/', v.StaffReportsView.as_view()),
    path('admin/reports/<int:pk>/resolve/', v.StaffReportResolveView.as_view()),
    path('address/', v.LastAddressView.as_view()),
    path('purchases/', v.PurchasesView.as_view()),
    path('orders/<int:pk>/cancel/', v.CancelView.as_view()),
]
