import os
import uuid

from django.core.exceptions import ValidationError
from django.utils.deconstruct import deconstructible
from PIL import Image

IMAGE_EXT = {'.jpg', '.jpeg', '.png', '.gif', '.webp'}
IMAGE_FORMATS = {'JPEG', 'PNG', 'GIF', 'WEBP'}
VIDEO_EXT = {'.mp4', '.webm', '.mov'}
MAX_IMAGE = 10 * 1024 * 1024
MAX_VIDEO = 50 * 1024 * 1024


@deconstructible
class UploadTo:
    """Random file names: never trust (or leak) the client-supplied name."""

    def __init__(self, folder):
        self.folder = folder

    def __call__(self, instance, filename):
        ext = os.path.splitext(filename)[1].lower()
        return f'{self.folder}/{uuid.uuid4().hex}{ext}'


def _check_image(f):
    if f.size > MAX_IMAGE:
        raise ValidationError('Images must be 10 MB or smaller.')
    try:
        img = Image.open(f)
        fmt = img.format
        img.verify()
    except Exception:
        raise ValidationError('This file is not a valid image.')
    finally:
        f.seek(0)
    if fmt not in IMAGE_FORMATS:
        raise ValidationError('Only JPG, PNG, GIF and WebP images are allowed.')


def _check_video(f, ext):
    if f.size > MAX_VIDEO:
        raise ValidationError('Videos must be 50 MB or smaller.')
    head = f.read(16)
    f.seek(0)
    is_mp4_family = head[4:8] == b'ftyp'          # mp4 / mov
    is_webm = head[:4] == b'\x1a\x45\xdf\xa3'     # webm / matroska
    if not ((ext in {'.mp4', '.mov'} and is_mp4_family) or (ext == '.webm' and is_webm)):
        raise ValidationError('This file is not a valid MP4, MOV or WebM video.')


def classify_upload(f, allow_video=True):
    """Validate an uploaded file by extension AND content; return 'image' or 'video'."""
    ext = os.path.splitext(f.name or '')[1].lower()
    if ext in IMAGE_EXT:
        _check_image(f)
        return 'image'
    if allow_video and ext in VIDEO_EXT:
        _check_video(f, ext)
        return 'video'
    raise ValidationError('Unsupported file type. Use JPG, PNG, GIF, WebP' + (', MP4, MOV or WebM.' if allow_video else '.'))


def validate_image_file(f):
    if classify_upload(f, allow_video=False) != 'image':
        raise ValidationError('An image is required.')
    return f
