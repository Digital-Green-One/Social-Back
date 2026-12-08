import io
import os
import uuid
import zipfile

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.deconstruct import deconstructible
from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 50_000_000  # decompression-bomb guard (oversized images fail validation)

IMAGE_EXT = {'.jpg', '.jpeg', '.png', '.gif', '.webp'}
IMAGE_FORMATS = {'JPEG', 'PNG', 'GIF', 'WEBP'}
VIDEO_EXT = {'.mp4', '.webm', '.mov'}
AUDIO_EXT = {'.mp3', '.m4a', '.ogg', '.wav'}
DOCUMENT_EXT = {'.pdf', '.docx', '.xlsx', '.pptx', '.txt'}
MAX_IMAGE = 10 * 1024 * 1024
MAX_VIDEO = 50 * 1024 * 1024
MAX_AUDIO = 20 * 1024 * 1024
MAX_DOCUMENT = 25 * 1024 * 1024
# What each Office format must contain to be that format (a .docx that is not a zip with word/document.xml is not a .docx).
OFFICE_MEMBER = {'.docx': 'word/document.xml', '.xlsx': 'xl/workbook.xml', '.pptx': 'ppt/presentation.xml'}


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


def _check_audio(f, ext):
    if f.size > MAX_AUDIO:
        raise ValidationError('Audio files must be 20 MB or smaller.')
    head = f.read(16)
    f.seek(0)
    ok = {
        '.mp3': head[:3] == b'ID3' or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0),   # tag, or an MPEG frame sync
        '.m4a': head[4:8] == b'ftyp',
        '.ogg': head[:4] == b'OggS',
        '.wav': head[:4] == b'RIFF' and head[8:12] == b'WAVE',
    }[ext]
    if not ok:
        raise ValidationError('This file is not a valid MP3, M4A, OGG or WAV audio file.')


def _check_document(f, ext):
    if f.size > MAX_DOCUMENT:
        raise ValidationError('Documents must be 25 MB or smaller.')
    if ext == '.pdf':
        head = f.read(5)
        f.seek(0)
        ok = head == b'%PDF-'
    elif ext in OFFICE_MEMBER:
        try:
            with zipfile.ZipFile(f) as z:               # reads the directory only: nothing is extracted
                ok = OFFICE_MEMBER[ext] in z.namelist()
        except zipfile.BadZipFile:
            ok = False
        finally:
            f.seek(0)
    else:                                               # .txt: UTF-8 text, no binary bytes
        data = f.read()
        f.seek(0)
        try:
            data.decode('utf-8')
            ok = b'\x00' not in data
        except UnicodeDecodeError:
            ok = False
    if not ok:
        raise ValidationError(f'This file is not a valid {ext[1:].upper()} document.')


def classify_upload(f, allow_video=True, allow=None):
    """Validate an uploaded file by extension AND content; return its kind: 'image', 'video', 'audio' or 'document'.

    `allow` is the set of kinds the caller accepts. Left out, it is images and videos (images only when `allow_video` is
    false), so adding audio and documents here does not widen any existing endpoint: each one opts in with its own `allow`."""
    allowed = set(allow) if allow is not None else ({'image', 'video'} if allow_video else {'image'})
    ext = os.path.splitext(f.name or '')[1].lower()
    if 'image' in allowed and ext in IMAGE_EXT:
        _check_image(f)
        return 'image'
    if 'video' in allowed and ext in VIDEO_EXT:
        _check_video(f, ext)
        return 'video'
    if 'audio' in allowed and ext in AUDIO_EXT:
        _check_audio(f, ext)
        return 'audio'
    if 'document' in allowed and ext in DOCUMENT_EXT:
        _check_document(f, ext)
        return 'document'
    names = {'image': ['JPG', 'PNG', 'GIF', 'WebP'], 'video': ['MP4', 'MOV', 'WebM'], 'audio': ['MP3', 'M4A', 'OGG', 'WAV'],
             'document': ['PDF', 'DOCX', 'XLSX', 'PPTX', 'TXT']}
    items = [n for k in ('image', 'video', 'audio', 'document') if k in allowed for n in names[k]]
    # Image-only keeps its original wording ("JPG, PNG, GIF, WebP."); two or more kinds read "A, B, C or D."
    listed = ', '.join(items) if allowed == {'image'} else ', '.join(items[:-1]) + ' or ' + items[-1]
    raise ValidationError(f'Unsupported file type. Use {listed}.')


def validate_image_file(f):
    if classify_upload(f, allow_video=False) != 'image':
        raise ValidationError('An image is required.')
    return f


def sanitize_image(f):
    """Re-encode an uploaded image so camera metadata (EXIF: GPS location, device, timestamps) is NOT stored or
    served. The orientation is applied first so photos are not rotated. Animated GIFs are kept as uploaded."""
    img = Image.open(f)
    fmt = img.format
    if fmt == 'GIF':
        f.seek(0)
        return f
    img = ImageOps.exif_transpose(img)
    if fmt == 'JPEG' and img.mode not in ('RGB', 'L'):
        img = img.convert('RGB')
    buf = io.BytesIO()
    params = {'quality': 88, 'optimize': True} if fmt in ('JPEG', 'WEBP') else {'optimize': True}
    img.save(buf, fmt, **params)      # no exif= argument -> metadata dropped
    return SimpleUploadedFile(f.name, buf.getvalue(), content_type=getattr(f, 'content_type', None))
