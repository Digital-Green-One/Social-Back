# 0011. Files live behind one storage setting, and "kind of file" is a registry

**Status:** accepted

## Context
Uploads were stored on the API server's disk and served by Django. That is fine for a demo and wrong for growth: a second API
server cannot see the first one's files, the disk fills, large videos tie up Python workers, and backups are awkward. The product
will also need more than photos and video (voice notes and music as mp3, documents as PDF/Office files), so the question is
not only *where* files go but *what* may be stored.

What the code already did right: every upload is a Django `FileField` using the default storage, names are random
(`UploadTo`), nothing reads `.path` or `MEDIA_ROOT`, and the database holds only a relative key (`posts/<uuid>.mp4`).

## Decision
**1. Where: one setting.** `config/storage.py::build_storages()` turns `STORAGE_BACKEND` into Django's `STORAGES`:

```
                       FileField (avatar, cover, post media, story, future attachments)
                                          │  default storage  (the only thing code touches)
                  ┌───────────────────────┴────────────────────────┐
        STORAGE_BACKEND=local                               STORAGE_BACKEND=s3
        MEDIA_ROOT on disk                      S3 / Cloudflare R2 / MinIO / Spaces (django-storages)
        Django serves /media/                   browser loads files from the bucket, or from a CDN host in front of it
```

Switching is environment variables only (`S3_BUCKET`, `S3_ENDPOINT_URL`, `S3_CUSTOM_DOMAIN`, `S3_SIGNED_URLS`, ... see
`.env.example`). Credentials may be omitted so an IAM role supplies them. `django-storages[s3]` is in `requirements-prod.txt`
only and is imported only when the S3 backend is chosen, so development needs nothing extra. The builder is a pure function,
so the configuration is unit-tested without boto3.

**2. What: a kind registry.** `apps/core/uploads.py::classify_upload(f, allow=...)` validates by extension *and content* and
returns the kind: `image` (Pillow, re-encoded to drop EXIF), `video` (container signature), `audio` (mp3, m4a, ogg, wav:
signature), `document` (pdf, docx, xlsx, pptx, txt: signature; Office files must be a zip holding the part that makes them
that format). Each kind has its own size cap. **Every caller opts in** to the kinds it wants; the default is still images and
video, so adding audio and documents here opened no endpoint (a test proves posts still refuse them). A future voice-note or
attachment feature calls `classify_upload(f, allow={'audio'})` and stores the file like any other.

## Moving existing files
The database stores relative keys, so nothing in it changes. Copy the files once, then set the variables:
`aws s3 sync media/ s3://<bucket>/media/` (or `rclone`), keeping the `S3_MEDIA_PREFIX` (default `media`). Old and new URLs
differ only in host, and API responses always use `file.url`, so clients follow automatically.

## Consequences
* **Public vs signed.** Default is public-read objects with unguessable names (the same exposure as `/media/` today). A private
  bucket with `S3_SIGNED_URLS=true` makes every URL expire (`S3_URL_EXPIRE`) at the cost of cache-unfriendly URLs; it cannot be
  combined with a CDN host (refused at startup).
* **Documents and audio need care when they are first exposed.** Serve documents with `Content-Disposition: attachment` and
  `X-Content-Type-Options: nosniff` (object metadata on the bucket, or a CDN rule), so an uploaded file is downloaded, never
  rendered as a page in our origin. No endpoint accepts them yet; this is a requirement for the first one that does.
* **Uploads still pass through Django** (up to 50 MB through the Next proxy). The next scaling step is direct-to-bucket uploads
  with pre-signed URLs and a validation pass afterwards; the registry's checks are written to run on any file object, so they
  can run on a downloaded sample as well as on an upload.
* **Not done, on purpose:** a copy-files management command (a one-off `sync` does it), virus scanning, per-user quotas.
* **Not verified against a real bucket.** The configuration is tested, and so is every upload/read/delete path against a
  storage that has no disk (an in-memory one). A test also builds the real `S3Storage` from these options when
  `django-storages` is installed (CI installs it). Before relying on it, run one real upload against your bucket.
