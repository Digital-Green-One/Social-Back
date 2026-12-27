from django.urls import path

from apps.posts.reports import ReportMessageView

from . import views

urlpatterns = [
    path('conversations/', views.ConversationListCreateView.as_view()),
    path('conversations/<int:pk>/', views.ConversationDetailView.as_view()),
    path('conversations/<int:pk>/messages/', views.MessageListCreateView.as_view()),
    path('conversations/<int:pk>/payment-request/', views.PaymentRequestView.as_view()),
    path('conversations/<int:pk>/split-bill/', views.SplitBillView.as_view()),
    path('conversations/<int:pk>/read/', views.MarkReadView.as_view()),
    path('conversations/<int:pk>/members/', views.MemberAddView.as_view()),
    path('conversations/<int:pk>/members/<int:user_id>/', views.MemberRemoveView.as_view()),
    path('conversations/<int:pk>/call/', views.ChatCallStateView.as_view()),
    path('messages/<int:pk>/report/', ReportMessageView.as_view()),
    path('groups/', views.GroupChatCreateView.as_view()),
    path('unread-count/', views.UnreadCountView.as_view()),
    path('ice-servers/', views.IceServersView.as_view()),
    path('group-calls/<int:group_id>/', views.GroupCallStateView.as_view()),
]
