"""Reading a video's length from its header, with no ffmpeg: checked against real files and against hand-built containers
for the layouts ffmpeg does not produce (64-bit boxes, version-1 headers, truncation)."""
import io
import struct

from django.test import SimpleTestCase

from apps.core.mediainfo import video_duration

from . import video_samples as real


def box(kind, body):
    return struct.pack('>I4s', 8 + len(body), kind) + body


def ftyp():
    return box(b'ftyp', b'isom\x00\x00\x02\x00isomiso2')


def mvhd(seconds, timescale=1000, version=0):
    if version == 1:
        body = b'\x01\x00\x00\x00' + b'\x00' * 16 + struct.pack('>IQ', timescale, int(seconds * timescale)) + b'\x00' * 80
    else:
        body = b'\x00\x00\x00\x00' + b'\x00' * 8 + struct.pack('>II', timescale, int(seconds * timescale)) + b'\x00' * 80
    return box(b'mvhd', body)


def length(data):
    return video_duration(io.BytesIO(data))


class RealFileTests(SimpleTestCase):
    def test_mp4_with_moov_first(self):
        self.assertAlmostEqual(length(real.MP4_MOOV_FIRST), 2.0, places=2)

    def test_mp4_with_moov_last(self):
        self.assertAlmostEqual(length(real.MP4_MOOV_LAST), 2.0, places=2)

    def test_webm(self):
        self.assertAlmostEqual(length(real.WEBM), 2.0, places=2)

    def test_browser_recording_without_a_duration_is_unknown_not_zero(self):
        self.assertIsNone(length(real.WEBM_NO_DURATION))

    def test_the_file_position_is_restored(self):
        f = io.BytesIO(real.MP4_MOOV_LAST)
        video_duration(f)
        self.assertEqual(f.tell(), 0)
        self.assertEqual(f.read(), real.MP4_MOOV_LAST)


class Mp4LayoutTests(SimpleTestCase):
    def test_version_0_and_version_1_headers(self):
        self.assertAlmostEqual(length(ftyp() + box(b'moov', mvhd(12.5))), 12.5)
        self.assertAlmostEqual(length(ftyp() + box(b'moov', mvhd(90, timescale=90000, version=1))), 90.0)

    def test_media_data_is_skipped_by_size_not_scanned(self):
        data = ftyp() + box(b'mdat', b'moov' + b'\x00' * 5000) + box(b'moov', mvhd(7))
        self.assertAlmostEqual(length(data), 7.0)

    def test_a_64_bit_box_size(self):
        big = struct.pack('>I4sQ', 1, b'mdat', 16 + 100) + b'\x00' * 100
        self.assertAlmostEqual(length(ftyp() + big + box(b'moov', mvhd(3))), 3.0)

    def test_a_last_box_that_runs_to_the_end(self):
        moov = box(b'moov', mvhd(4))
        open_ended = struct.pack('>I4s', 0, b'moov') + moov[8:]
        self.assertAlmostEqual(length(ftyp() + open_ended), 4.0)

    def test_nothing_readable_gives_none(self):
        self.assertIsNone(length(ftyp()))                                           # no moov
        self.assertIsNone(length(ftyp() + box(b'moov', box(b'trak', b'\x00' * 8))))  # no mvhd
        self.assertIsNone(length(ftyp() + box(b'moov', mvhd(5, timescale=0))))      # a zero timescale must not divide
        self.assertIsNone(length(ftyp() + box(b'moov', mvhd(5))[:20]))              # cut off mid-header

    def test_garbage_and_empty_input(self):
        for data in (b'', b'\x00' * 3, b'not a video at all', b'\xff' * 100, real.MP4_MOOV_LAST[:40], real.WEBM[:30]):
            self.assertIsNone(length(data), data[:10])

    def test_a_box_claiming_to_be_smaller_than_its_header_does_not_loop(self):
        self.assertIsNone(length(ftyp() + struct.pack('>I4s', 4, b'free') * 5))
