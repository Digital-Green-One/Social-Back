"""The rules for a reel, kept apart from the view so they read as one list.

A reel is a post of kind 'reel': exactly one video of at most REEL_MAX_SECONDS, public, not in a group. Everything else about
it (reactions, comments, shares, saves, reports, blocking, moderation) is the ordinary post code, because it *is* a post.
The length comes from the video's own header (core/mediainfo.py); a video whose length cannot be read is refused, since the
limit could not be enforced for it."""
from django.conf import settings
from rest_framework import serializers

from apps.core.mediainfo import video_duration

from .models import Post


def check_reel(data, files, kinds):
    """Raise a readable 400 unless this request describes a valid reel."""
    if data.get('group'):
        raise serializers.ValidationError({'detail': 'A reel cannot be posted in a group.'})
    if data['privacy'] != Post.PUBLIC:
        raise serializers.ValidationError({'privacy': ['Reels are public.']})
    if len(files) != 1 or kinds != ['video']:
        raise serializers.ValidationError({'media': ['A reel is exactly one video.']})
    seconds = video_duration(files[0])
    if seconds is None or seconds <= 0:
        raise serializers.ValidationError({'media': ['Could not read the length of this video. Use an MP4 or MOV file.']})
    limit = settings.REEL_MAX_SECONDS
    if seconds > limit:
        raise serializers.ValidationError({'media': [f'Reels can be at most {limit} seconds; this video is {round(seconds)} seconds.']})
