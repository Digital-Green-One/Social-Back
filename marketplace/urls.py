from django.urls import path

from . import views

urlpatterns = [
    path('listings/', views.ListingListCreateView.as_view()),
    path('listings/<int:post_id>/', views.ListingDetailView.as_view()),
    path('options/', views.OptionsView.as_view()),
]
