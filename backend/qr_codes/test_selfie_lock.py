"""B1 (load test): two selfie searches in one process must never be inside
dlib at the same time. A fake library records how many calls overlap, so no
real dlib is needed."""

import contextlib
import threading
import time
from unittest import mock

from django.test import SimpleTestCase

from . import services


class _OverlapRecordingLibrary:
    """Stands in for face_recognition. Each call sleeps a little and records
    the largest number of calls that were running at once."""

    def __init__(self):
        self._guard = threading.Lock()
        self.inside = 0
        self.max_inside = 0
        self.calls = 0

    def _enter(self):
        with self._guard:
            self.inside += 1
            self.calls += 1
            self.max_inside = max(self.max_inside, self.inside)
        time.sleep(0.05)
        with self._guard:
            self.inside -= 1

    def face_locations(self, image_array, number_of_times_to_upsample=1):
        self._enter()
        return [(0, 10, 10, 0)]

    def face_encodings(self, image_array, known_face_locations=None, num_jitters=1):
        self._enter()
        return [[0.0] * 128]


def _run_two_at_once(library):
    barrier = threading.Barrier(2)
    errors = []

    def search():
        try:
            barrier.wait(timeout=5)
            services._largest_face_encoding(library, object())
        except Exception as error:  # noqa: BLE001 - reported by the test
            errors.append(error)

    threads = [threading.Thread(target=search) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    return errors


class SelfieDlibLockTests(SimpleTestCase):
    def test_two_concurrent_selfies_never_overlap_inside_the_library(self):
        library = _OverlapRecordingLibrary()

        errors = _run_two_at_once(library)

        self.assertEqual(errors, [])
        self.assertEqual(library.calls, 4)  # face_locations + face_encodings per selfie
        self.assertEqual(library.max_inside, 1)

    def test_without_the_lock_the_calls_do_overlap(self):
        # Control: proves the test above would catch a missing lock.
        library = _OverlapRecordingLibrary()

        with mock.patch.object(services, "_DLIB_LOCK", contextlib.nullcontext()):
            errors = _run_two_at_once(library)

        self.assertEqual(errors, [])
        self.assertEqual(library.max_inside, 2)

    def test_the_lock_is_released_when_no_face_is_found(self):
        library = mock.Mock()
        library.face_locations.return_value = []

        with self.assertRaises(services.QRCodeError):
            services._largest_face_encoding(library, object())

        self.assertFalse(services._DLIB_LOCK.locked())
        self.assertEqual(library.face_locations.call_count, 2)  # normal scale, then upsampled
