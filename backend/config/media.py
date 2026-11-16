import mimetypes
import re
from pathlib import Path

from django.conf import settings
from django.http import Http404, HttpResponse, StreamingHttpResponse


RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")
CHUNK_SIZE = 64 * 1024


def _file_chunks(path, start=0, length=None):
    with path.open("rb") as source:
        source.seek(start)
        remaining = length
        while remaining is None or remaining > 0:
            chunk = source.read(CHUNK_SIZE if remaining is None else min(CHUNK_SIZE, remaining))
            if not chunk:
                break
            if remaining is not None:
                remaining -= len(chunk)
            yield chunk


def _requested_range(value, size):
    match = RANGE_RE.fullmatch(value.strip())
    if not match or size == 0:
        return None

    first, last = match.groups()
    if not first and not last:
        return None

    if first:
        start = int(first)
        if start >= size:
            return None
        end = min(int(last), size - 1) if last else size - 1
        if end < start:
            return None
        return start, end

    suffix_length = int(last)
    if suffix_length <= 0:
        return None
    return max(0, size - suffix_length), size - 1


def serve_file(request, requested: Path):
    """Stream a file with HTTP Range support (browsers need 206 to seek)."""
    if not requested.is_file():
        raise Http404
    size = requested.stat().st_size
    content_type = mimetypes.guess_type(requested.name)[0] or "application/octet-stream"
    range_header = request.headers.get("Range")

    if range_header:
        byte_range = _requested_range(range_header, size)
        if byte_range is None:
            response = HttpResponse(status=416)
            response["Content-Range"] = f"bytes */{size}"
            response["Accept-Ranges"] = "bytes"
            return response
        start, end = byte_range
        response = StreamingHttpResponse(
            _file_chunks(requested, start=start, length=end - start + 1),
            status=206,
            content_type=content_type,
        )
        response["Content-Range"] = f"bytes {start}-{end}/{size}"
        response["Content-Length"] = str(end - start + 1)
    else:
        response = StreamingHttpResponse(_file_chunks(requested), content_type=content_type)
        response["Content-Length"] = str(size)

    response["Accept-Ranges"] = "bytes"
    return response


def safe_path(root, relative):
    """root/relative, refusing anything that escapes root."""
    root = Path(root).resolve()
    requested = (root / str(relative).lstrip("/")).resolve()
    try:
        requested.relative_to(root)
    except ValueError as exc:
        raise Http404 from exc
    return requested


def media_file(request, path):
    return serve_file(request, safe_path(settings.MEDIA_ROOT, path))
