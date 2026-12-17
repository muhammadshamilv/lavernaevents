"""Selfie uploads stay in memory (Phase 4).

Django's default upload handlers write any file larger than
FILE_UPLOAD_MAX_MEMORY_SIZE (5 MB here) to a temporary file on the server's
disk while the request runs. A selfie may be up to 8 MB, so without this a
large selfie would briefly sit on disk. The selfie endpoint installs this
handler instead, so every selfie is held in memory only and dropped when
the request ends. The request size is capped first
(MAX_SELFIE_REQUEST_BYTES), which bounds the memory one request can use.
"""

from django.core.files.uploadhandler import MemoryFileUploadHandler


class InMemoryOnlyUploadHandler(MemoryFileUploadHandler):
    """MemoryFileUploadHandler without its size switch: it always keeps the
    file in memory and never hands it on to a temporary-file handler."""

    def handle_raw_input(self, input_data, META, content_length, boundary, encoding=None):
        self.activated = True
