from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.mixins import paginate
from apps.core.pagination import NewestFirstCursor

from .models import Notification
from .serializers import NotificationSerializer


class NotificationList(APIView):
    def get(self, request):
        qs = Notification.objects.filter(recipient=request.user).select_related('actor', 'group', 'conversation')
        return paginate(self, request, qs, NewestFirstCursor, NotificationSerializer)


@api_view(['GET'])
def unread_count(request):
    return Response({'count': Notification.objects.filter(recipient=request.user, read=False).count()})


@api_view(['POST'])
def mark_all_read(request):
    Notification.objects.filter(recipient=request.user, read=False).update(read=True)
    return Response(status=204)


@api_view(['POST'])
def mark_read(request, pk):
    n = get_object_or_404(Notification, pk=pk, recipient=request.user)
    if not n.read:
        n.read = True
        n.save(update_fields=['read'])
    return Response(status=204)
