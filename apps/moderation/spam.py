"""Lightweight automatic spam detection.

Not machine learning: three cheap, explainable heuristics that catch the most common abuse (copy-paste floods,
link dumping by brand-new accounts). A hit never deletes anything; it files a report with reporter=NULL so a human
moderator decides. Thresholds are constants so they are easy to tune.
"""
import re
from datetime import timedelta

from django.utils import timezone

from apps.posts.models import Post, Report

URL_RE = re.compile(r'https?://\S+|www\.\S+', re.I)
DUPLICATE_LIMIT = 3          # same text posted this many times in 24h
NEW_ACCOUNT = timedelta(hours=48)
LINK_POSTS_LIMIT = 3         # link-bearing posts by a new account within 1h
LINKS_PER_POST_LIMIT = 6


def _normalise(text):
    return re.sub(r'\W+', ' ', text.lower()).strip()


def spam_reasons(post):
    text = post.content or ''
    if post.kind == Post.SHARE or not text.strip():
        return []
    now = timezone.now()
    reasons = []

    norm = _normalise(text)
    if len(norm) >= 20:
        recent = Post.objects.filter(author=post.author, created_at__gte=now - timedelta(hours=24)).values_list('content', flat=True)
        if sum(1 for c in recent if _normalise(c) == norm) >= DUPLICATE_LIMIT:
            reasons.append(f'same text posted {DUPLICATE_LIMIT}+ times in 24h')

    links = len(URL_RE.findall(text))
    if links >= LINKS_PER_POST_LIMIT:
        reasons.append(f'{links} links in one post')
    if links and now - post.author.date_joined < NEW_ACCOUNT:
        recent_link_posts = sum(
            1 for c in Post.objects.filter(author=post.author, created_at__gte=now - timedelta(hours=1)).values_list('content', flat=True)
            if URL_RE.search(c or ''))
        if recent_link_posts >= LINK_POSTS_LIMIT:
            reasons.append(f'new account posted links {LINK_POSTS_LIMIT}+ times in 1h')
    return reasons


def check_post(post):
    """Create an automatic spam report for `post` if it trips a heuristic (once per post)."""
    reasons = spam_reasons(post)
    if not reasons:
        return None
    if Report.objects.filter(post=post, reporter__isnull=True).exists():
        return None
    return Report.objects.create(post=post, reporter=None, reason='spam', details='Automatic filter: ' + '; '.join(reasons))
