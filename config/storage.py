"""Where uploaded files live: on local disk, or in an S3-compatible bucket (AWS S3, Cloudflare R2, MinIO, DigitalOcean Spaces...).

Every upload in the project (avatars, covers, post media, stories, and any future audio or document attachment) is a Django
`FileField` that uses the *default storage*. No code reads `.path` or `MEDIA_ROOT` directly, so moving to object storage is a
configuration change, not a code change: set STORAGE_BACKEND=s3 and the bucket variables below, then copy the existing files
across once (see docs/adr/0011-object-storage-and-file-kinds.md).

    STORAGE_BACKEND=local          default: MEDIA_ROOT on disk, served by Django at /media/ (or nginx)
    STORAGE_BACKEND=s3
      S3_BUCKET=...                required
      S3_REGION=...                optional
      S3_ENDPOINT_URL=...          optional: R2, MinIO, Spaces, or any S3-compatible service
      S3_ACCESS_KEY_ID / S3_SECRET_ACCESS_KEY    optional: omit to use the platform's credential chain (an IAM role)
      S3_MEDIA_PREFIX=media        key prefix inside the bucket
      S3_CUSTOM_DOMAIN=...         optional: a CDN host in front of the bucket (public files only)
      The standard AWS names work too: AWS_STORAGE_BUCKET_NAME, AWS_REGION, AWS_ENDPOINT_URL_S3, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY
                                   (an S3_ name wins when both are set)
      S3_SIGNED_URLS=false         true: private bucket, every URL is signed and expires after S3_URL_EXPIRE seconds
      S3_URL_EXPIRE=3600

This is a pure function of its input so it can be tested without boto3 installed; the S3 backend itself comes from
`django-storages[s3]` (requirements-prod.txt) and is only imported when it is selected."""

LOCAL, S3 = 'local', 's3'
STATIC = {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}


def _flag(value):
    return str(value or '').strip().lower() in ('1', 'true', 'yes', 'on')


AWS_NAMES = {'S3_BUCKET': 'AWS_STORAGE_BUCKET_NAME', 'S3_REGION': 'AWS_REGION', 'S3_ENDPOINT_URL': 'AWS_ENDPOINT_URL_S3',
             'S3_ACCESS_KEY_ID': 'AWS_ACCESS_KEY_ID', 'S3_SECRET_ACCESS_KEY': 'AWS_SECRET_ACCESS_KEY'}


def _value(env, name):
    return (env.get(name) or env.get(AWS_NAMES.get(name, '')) or '').strip()


def build_storages(env):
    """Return Django's STORAGES setting for the environment mapping `env` (normally os.environ)."""
    backend = (env.get('STORAGE_BACKEND') or LOCAL).strip().lower()
    if backend == LOCAL:
        # No OPTIONS: FileSystemStorage then reads MEDIA_ROOT / MEDIA_URL lazily, which tests and deployments override.
        return {'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'}, 'staticfiles': STATIC}
    if backend != S3:
        raise RuntimeError(f'STORAGE_BACKEND must be "{LOCAL}" or "{S3}", not "{backend}"')

    bucket = _value(env, 'S3_BUCKET')
    if not bucket:
        raise RuntimeError('S3_BUCKET (or AWS_STORAGE_BUCKET_NAME) must be set when STORAGE_BACKEND=s3')
    signed = _flag(env.get('S3_SIGNED_URLS'))
    domain = (env.get('S3_CUSTOM_DOMAIN') or '').strip()
    if signed and domain:
        raise RuntimeError('S3_SIGNED_URLS and S3_CUSTOM_DOMAIN cannot be combined: a CDN host serves public files, '
                           'signed URLs go straight to the bucket')

    options = {
        'bucket_name': bucket,
        'location': (env.get('S3_MEDIA_PREFIX') or 'media').strip('/'),
        'file_overwrite': False,        # never replace an object that already has this key
        'default_acl': None,            # modern buckets have ACLs disabled; access is the bucket policy's job
        'querystring_auth': signed,
        'querystring_expire': int(env.get('S3_URL_EXPIRE') or 3600),
    }
    for option, var in (('region_name', 'S3_REGION'), ('endpoint_url', 'S3_ENDPOINT_URL'), ('custom_domain', 'S3_CUSTOM_DOMAIN'),
                        ('access_key', 'S3_ACCESS_KEY_ID'), ('secret_key', 'S3_SECRET_ACCESS_KEY')):
        value = _value(env, var)
        if value:
            options[option] = value
    return {'default': {'BACKEND': 'storages.backends.s3.S3Storage', 'OPTIONS': options}, 'staticfiles': STATIC}


def serves_media_locally(env):
    """Only the local backend has files for Django to serve at /media/."""
    return (env.get('STORAGE_BACKEND') or LOCAL).strip().lower() == LOCAL
