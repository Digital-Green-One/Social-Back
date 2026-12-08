# 0012. Reels are posts of kind "reel"

**Status:** accepted

## Context
Short video is how many people now discover content. The platform already stores video on posts and stories, but "a post
with a video attached" is a different experience from a full-screen, swipe-through, autoplaying feed with a length limit.

## Decision
A reel is `Post.kind = 'reel'`, the same pattern as listings ([ADR 0005](0005-listing-is-a-post.md)): reactions, comments,
shares, saves, reports, blocking, moderation and the single visibility function ([ADR 0001](0001-one-visibility-function.md))
apply unchanged. What is specific to reels:

* **Rules** (`apps/posts/reels.py`): exactly one video, at most `REEL_MAX_SECONDS` (default 60), public, not in a group. A
  video whose length cannot be read is refused, because the limit could not be enforced for it.
* **Length without ffmpeg** (`apps/core/mediainfo.py`): read from the container header (`mvhd` in MP4/MOV, `Duration` in
  WebM) in pure Python, so it works in the slim production image and in tests. It was checked against `ffprobe` on real files,
  including MP4 with `moov` at the end and a browser-style WebM with no duration (unknown, not zero). `PostMedia.duration`
  stores it for every video, so the API can show it.
* **Endpoint:** `GET /posts/reels/` (cursor, newest first) = `visible_posts` + kind reel + public. Reels also appear in the
  normal feed and explore as ordinary video posts.
* **Web:** `/reels` is a vertical scroll-snapping viewer: the video mostly on screen plays (muted until the person taps the
  sound button, a browser rule), every other one pauses, only the neighbouring reels have their video loaded, arrow keys move
  between them, and people who prefer reduced motion get native controls and no autoplay. `/reels/new` checks the length in the
  browser first so a too-long video is not uploaded for nothing; the server rule is the one that counts.

## Consequences
* New post features reach reels for free. A reel made friends-only later simply leaves the reels feed.
* The length is what the file *says*. A crafted header can lie about its length; the 50 MB cap still bounds the size, and real
  inspection is part of the transcoding step below.
* Browser recordings (MediaRecorder WebM) carry no duration and are refused with a message pointing to MP4.
* Reels feed is pure recency. Ranking by engagement is on the roadmap.

## Not built yet (Step B, before real traffic)
Background transcoding to H.264 MP4 and a poster image/thumbnail (needs ffmpeg and a job queue), HLS or at least byte-range
friendly delivery from object storage plus a CDN ([ADR 0011](0011-object-storage-and-file-kinds.md) makes the storage part a
configuration change), image/video content moderation, and engagement ranking.
