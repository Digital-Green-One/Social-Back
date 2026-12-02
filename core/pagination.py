from rest_framework.pagination import CursorPagination, PageNumberPagination


class StandardPage(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 50


class NewestFirstCursor(CursorPagination):
    """Stable under inserts; used for feeds, notifications, messages."""
    ordering = '-id'
    page_size = 10
    page_size_query_param = 'page_size'
    max_page_size = 50


class OldestFirstCursor(CursorPagination):
    ordering = 'id'
    page_size = 15
    page_size_query_param = 'page_size'
    max_page_size = 50
