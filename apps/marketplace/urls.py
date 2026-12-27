from django.urls import path

from . import jobs
from . import search_api as sa
from . import task_api as t
from . import views

urlpatterns = [
    path('listings/', views.ListingListCreateView.as_view()),
    path('listings/<int:post_id>/', views.ListingDetailView.as_view()),
    path('listings/<int:post_id>/offers/', views.OfferListCreateView.as_view()),
    path('listings/<int:post_id>/buyers/', views.BuyerCandidatesView.as_view()),
    path('offers/<int:pk>/', views.OfferDetailView.as_view()),
    path('stats/', views.SellerStatsView.as_view()),
    path('options/', views.OptionsView.as_view()),
    path('searches/', sa.SavedSearchListView.as_view()),
    path('searches/<int:pk>/', sa.SavedSearchDetailView.as_view()),
    path('jobs/', jobs.JobListCreateView.as_view()),
    path('jobs/<int:pk>/', jobs.JobDetailView.as_view()),
    path('tasks/', t.TaskListCreateView.as_view()),
    path('tasks/<int:pk>/', t.TaskDetailView.as_view()),
    path('tasks/<int:pk>/cancel/', t.TaskCancelView.as_view()),
    path('tasks/<int:pk>/bids/', t.TaskBidView.as_view()),
    path('tasks/<int:pk>/step-back/', t.TaskStepBackView.as_view()),
    path('bids/<int:pk>/accept/', t.BidActionView.as_view(action='accept')),
    path('bids/<int:pk>/decline/', t.BidActionView.as_view(action='decline')),
    path('bids/<int:pk>/withdraw/', t.BidActionView.as_view(action='withdraw')),
]
