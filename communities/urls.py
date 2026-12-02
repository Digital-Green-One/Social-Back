from rest_framework.routers import SimpleRouter

from . import views

router = SimpleRouter()
router.register('groups', views.GroupViewSet, basename='group')
urlpatterns = router.urls
