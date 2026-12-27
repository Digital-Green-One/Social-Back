"""Link previews: what a shared link may show to someone who is not signed in.

When a link to a listing, post or profile is pasted into a chat app or a search engine, the program that fetches it has no account.
The web pages call these endpoints on its behalf to fill the page's title and picture tags. A listing also has a page a visitor can read
without an account, so it returns the whole advert (text and photos), and visitors can browse what is for sale, the open tasks and the jobs. Only what those need is returned, and only for things that are
public to anyone:

  * a post, reel or listing that is public, personal (not in a group), not hidden by a moderator, by an active member;
  * a member's name, username, bio and photo;
  * an open task or job: what, where and the pay, never who posted it.

Everything else (friends-only and group content, shares, comments, counts, contact details) answers 404, the same as an item
that does not exist, so a visitor cannot tell the two apart. PUBLIC_PREVIEWS=false turns the whole thing off."""
from django.conf import settings
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.text import Truncator
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import MEMBER, User
from apps.marketplace.jobs import open_jobs
from apps.marketplace.models import Listing, Task
from apps.posts.models import Post, PostMedia

from .pagination import NewestFirstCursor
from .places import CITIES
from .throttles import PublicThrottle


def snippet(text, limit=200):
    """One tidy line for a card: whitespace collapsed, cut to `limit` characters with an ellipsis."""
    return Truncator(' '.join((text or '').split())).chars(limit)


def _url(f):
    try:
        return f.url if f else None
    except ValueError:
        return None


def _person(u):
    return {'username': u.username, 'name': u.full_name, 'avatar': _url(u.avatar), 'verified_seller': u.seller_verified_at is not None}


class PublicView(APIView):
    authentication_classes = []            # a token (even a stale one) must never change what an anonymous visitor sees
    permission_classes = [AllowAny]
    throttle_classes = [PublicThrottle]

    def initial(self, request, *args, **kwargs):
        if not settings.PUBLIC_PREVIEWS:
            raise Http404
        super().initial(request, *args, **kwargs)

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        if response.status_code == 200:
            response['Cache-Control'] = 'public, max-age=60'      # crawlers and the web server's own cache may keep it a minute
        return response


def public_posts():
    """The posts a stranger may see: public, personal, not hidden, by an active member, and not a share (a share would
    drag in the visibility of the post it shares)."""
    return (Post.objects.filter(privacy=Post.PUBLIC, group__isnull=True, is_hidden=False, author__is_active=True, author__is_staff=False)
            .exclude(kind=Post.SHARE).select_related('author', 'listing').prefetch_related('media'))


def images(post):
    return [_url(m.file) for m in post.media.all() if m.type == PostMedia.IMAGE]       # prefetched, ordered by position


def first_image(post):
    return next(iter(images(post)), None)


class PublicPostView(PublicView):
    """`GET /api/public/posts/<id>/` for a post or a reel."""

    def get(self, request, pk):
        post = get_object_or_404(public_posts().exclude(kind=Post.LISTING), pk=pk)
        return Response({'type': post.kind, 'id': post.pk, 'text': snippet(post.content), 'image': first_image(post),
                         'has_video': any(m.type == PostMedia.VIDEO for m in post.media.all()),
                         'author': _person(post.author), 'created_at': post.created_at})


class PublicListingView(PublicView):
    """`GET /api/public/listings/<post id>/`. Sold listings are shown too (marked sold): the link in an old chat should still work."""

    def get(self, request, pk):
        post = get_object_or_404(public_posts().filter(kind=Post.LISTING), pk=pk)
        li = post.listing
        return Response({'type': 'listing', 'id': post.pk, 'title': li.title, 'description': snippet(post.content), 'text': post.content,
                         'price': str(li.price), 'currency': li.currency, 'status': li.status, 'quantity': li.quantity, 'condition': li.condition,
                         'category': li.category, 'location': li.location, 'city': li.city, 'image': first_image(post), 'images': images(post),
                         'seller': _person(post.author), 'created_at': post.created_at})


class PublicProfileView(PublicView):
    """`GET /api/public/users/<username>/`."""

    def get(self, request, username):
        u = get_object_or_404(User.objects.filter(**MEMBER), username=username)
        return Response({**_person(u), 'bio': snippet(u.bio, 160)})


# ---- browsing ----------------------------------------------------------------------------------------------------------
SITEMAP_MAX = 5000            # shortcut: the newest 5,000 of each kind, split the sitemap into several files when a kind grows past it


def for_sale():
    return public_posts().filter(kind=Post.LISTING, listing__status=Listing.AVAILABLE)


def open_tasks():
    if not (settings.FINTECH_ENABLED and settings.FINTECH_DIRECT_ENABLED):      # the same switch as the Tasks pages
        return Task.objects.none()
    return Task.objects.filter(status=Task.OPEN, poster__is_active=True, poster__is_staff=False)


def listing_card(post):
    li = post.listing
    return {'id': post.pk, 'title': li.title, 'price': str(li.price), 'currency': li.currency, 'location': li.location, 'city': li.city, 'image': first_image(post)}


def task_card(t):
    return {'id': t.pk, 'title': t.title, 'details': t.details, 'budget': str(t.budget), 'currency': t.currency, 'city': t.city, 'area': t.area,
            'hours': t.hours, 'remote': t.remote, 'days': t.days, 'skills': t.skills, 'created_at': t.created_at}


def job_card(j):
    return {'id': j.pk, 'title': j.title, 'details': j.details, 'pay': j.pay, 'kind': j.kind, 'city': j.city, 'area': j.area, 'created_at': j.created_at}


class PublicListView(PublicView):
    """One page of cards, newest first: `?q=`, `?city=` and, for listings, `?category=`."""
    fields, city, card = (), '', None

    def rows(self):
        raise NotImplementedError

    def get(self, request):
        p, qs = request.query_params, self.rows()
        if p.get('city'):
            qs = qs.filter(**{self.city: p['city']})
        q = (p.get('q') or '').strip()
        if q:
            match = Q()
            for f in self.fields:
                match |= Q(**{f'{f}__icontains': q})
            qs = qs.filter(match)
        paginator = NewestFirstCursor()
        page = paginator.paginate_queryset(qs, request, view=self)
        return paginator.get_paginated_response([type(self).card(x) for x in page])


class PublicListingsView(PublicListView):
    """`GET /api/public/listings/`: what is for sale."""
    fields, city, card = ('listing__title', 'content', 'listing__location'), 'listing__city', staticmethod(listing_card)

    def rows(self):
        category = self.request.query_params.get('category')
        return for_sale().filter(listing__category=category) if category else for_sale()


class PublicTasksView(PublicListView):
    """`GET /api/public/tasks/`: the open tasks."""
    fields, city, card = ('title', 'details', 'area'), 'city', staticmethod(task_card)

    def rows(self):
        return open_tasks()


class PublicTaskView(PublicView):
    """`GET /api/public/tasks/<id>/`. Only while it is open."""

    def get(self, request, pk):
        return Response(task_card(get_object_or_404(open_tasks(), pk=pk)))


class PublicJobsView(PublicListView):
    """`GET /api/public/jobs/`: the jobs people are hiring for."""
    fields, city, card = ('title', 'details', 'area'), 'city', staticmethod(job_card)

    def rows(self):
        return open_jobs()


class PublicJobView(PublicView):
    """`GET /api/public/jobs/<id>/`. Only while it is up."""

    def get(self, request, pk):
        return Response(job_card(get_object_or_404(open_jobs(), pk=pk)))


class PublicOptionsView(PublicView):
    """What the browsing filters offer."""

    def get(self, request):
        return Response({'categories': Listing.CATEGORIES, 'cities': CITIES})


class PublicSitemapView(PublicView):
    """`GET /api/public/sitemap/`: id and date of what a search engine may list, and the cities that have something in them."""

    def get(self, request):
        kinds = {'listings': for_sale(), 'tasks': open_tasks(), 'jobs': open_jobs()}
        cities = set()
        for k, qs in kinds.items():
            cities |= set(qs.order_by().values_list('listing__city' if k == 'listings' else 'city', flat=True).distinct())
        return Response({**{k: list(qs.order_by('-id').values('id', 'created_at')[:SITEMAP_MAX]) for k, qs in kinds.items()},
                         'cities': [c for c in CITIES if c in cities and c != 'Other']})
