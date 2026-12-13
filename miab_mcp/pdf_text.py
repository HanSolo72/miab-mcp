"""Bounded PDF extraction in a short-lived child process."""

import io
import json
import logging
import sys


ATTACHMENT_BYTES_MAX = 5 * 1024 * 1024
ATTACHMENT_TEXT_MAX = 12_000
PDF_PAGES_MAX = 30
PDF_TIMEOUT = 7


def extract(payload: bytes) -> dict:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(payload), strict=False)
    if reader.is_encrypted:
        return {"error": "attachment_encrypted"}
    pages = len(reader.pages)
    text = ""
    for index in range(min(pages, PDF_PAGES_MAX)):
        page = (reader.pages[index].extract_text() or "").strip()
        if page:
            text = "\n".join(filter(None, (text, page)))
            if len(text) > ATTACHMENT_TEXT_MAX:
                break
    truncated = pages > PDF_PAGES_MAX or len(text) > ATTACHMENT_TEXT_MAX
    return {"status": "available" if text else ("limit_reached" if truncated else "no_text_layer"),
            "text": text[:ATTACHMENT_TEXT_MAX], "truncated": truncated}


def main() -> None:
    if sys.platform.startswith("linux"):
        import resource

        limit = 256 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        resource.setrlimit(resource.RLIMIT_CPU, (6, 6))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    logging.disable(logging.CRITICAL)
    try:
        payload = sys.stdin.buffer.read(ATTACHMENT_BYTES_MAX + 1)
        if len(payload) > ATTACHMENT_BYTES_MAX:
            result = {"error": "attachment_too_large"}
        else:
            result = extract(payload)
    except MemoryError:
        result = {"error": "attachment_processing_limit"}
    except Exception:
        # Parser errors can contain document data; send only a stable error code.
        result = {"error": "attachment_invalid"}
    sys.stdout.write(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
