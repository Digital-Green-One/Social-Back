from rest_framework.response import Response


class ListWithContextMixin:
    """list() that lets a view compute batch data for the page (avoids N+1 in serializers)."""

    def build_list_context(self, items):
        return {}

    def list(self, request, *args, **kwargs):
        qs = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(qs)
        items = page if page is not None else list(qs)
        ctx = self.get_serializer_context()
        ctx.update(self.build_list_context(items))
        ser = self.get_serializer(items, many=True, context=ctx)
        return self.get_paginated_response(ser.data) if page is not None else Response(ser.data)


def paginate(view, request, qs, paginator_cls, serializer_cls, extra_context=None):
    paginator = paginator_cls()
    page = paginator.paginate_queryset(qs, request, view=view)
    ctx = {'request': request, **(extra_context or {})}
    return paginator.get_paginated_response(serializer_cls(page, many=True, context=ctx).data)
