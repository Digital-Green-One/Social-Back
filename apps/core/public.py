"""Link previews: what a shared link may show to someone who is not signed in.

When a link to a listing, post or profile is pasted into a chat app or a search engine, the program that fetches it has no account.
The web pages call these endpoints on its behalf to fill the page's title and picture tags. A listing also has a page a visitor can read
without an account, so it returns the whole advert (text and photos). Only what those need is returned, and only for things that are
public to anyone:

  * a post, reel or listing that is public, personal (not in a group), not hidden by a moderator, by an active member;
  * a member's name, username, bio and photo.

Everything else (friends-only and group content, shares, comments, counts, contact details) answers 404, the same as an item
that does not exist, so a visitor cannot tell the two apart. PUBLIC_PREVIEWS=false turns the whole thing off."""
from django.conf import settings
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.text import Truncator
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.posts.models import Post, PostMedia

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
    return {'username': u.username, 'name': u.full_name, 'avatar': _url(u.avatar)}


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
    return (Post.objects.filter(privacy=Post.PUBLIC, group__isnull=True, is_hidden=False, author__is_active=True)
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
        u = get_object_or_404(User.objects.filter(is_active=True), username=username)
        return Response({**_person(u), 'bio': snippet(u.bio, 160)})
