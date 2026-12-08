from django.urls import path

from . import views

urlpatterns = [
    path('listings/', views.ListingListCreateView.as_view()),
    path('listings/<int:post_id>/', views.ListingDetailView.as_view()),
    path('listings/<int:post_id>/offers/', views.OfferListCreateView.as_view()),
    path('listings/<int:post_id>/buyers/', views.BuyerCandidatesView.as_view()),
    path('offers/<int:pk>/', views.OfferDetailView.as_view()),
    path('stats/', views.SellerStatsView.as_view()),
    path('options/', views.OptionsView.as_view()),
]
