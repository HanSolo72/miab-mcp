"""Select and decode one authorized MIME part without fetching the full mail."""

from __future__ import annotations

import base64
import binascii
import json
import quopri
import re
import subprocess
import sys
from dataclasses import dataclass
from email.header import decode_header, make_header
from email.utils import collapse_rfc2231_value, decode_params, unquote
from pathlib import Path

from .pdf_text import ATTACHMENT_BYTES_MAX, ATTACHMENT_TEXT_MAX, PDF_TIMEOUT


ATTACHMENT_WIRE_MAX = 8 * 1024 * 1024
ATTACHMENT_COUNT_MAX = 50
DIRECT_ENCODINGS = {"7bit", "8bit", "binary"}
SUPPORTED_TYPES = {"application/pdf", "text/plain"}


class AttachmentError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def ascii_value(value) -> str:
    return value.decode("ascii", errors="replace").lower() if isinstance(value, bytes) else ""


def mime_params(values) -> dict:
    if not isinstance(values, tuple):
        return {}
    pairs = [(ascii_value(key), value.decode("utf-8", errors="replace"))
             for key, value in zip(values[::2], values[1::2]) if isinstance(value, bytes)]
    try:
        return {key: collapse_rfc2231_value(value) if isinstance(value, tuple) else unquote(value)
                for key, value in decode_params([("", ""), *pairs])[1:]}
    except (ValueError, LookupError, TypeError):
        return dict(pairs)


@dataclass(frozen=True)
class Attachment:
    section: str
    filename: str | None
    content_type: str
    charset: str | None
    encoding: str
    wire_size: int

    def metadata(self) -> dict:
        return {"filename": self.filename, "content_type": self.content_type,
                "size_bytes": self.wire_size if self.encoding in DIRECT_ENCODINGS else None,
                "encoded_size_bytes": self.wire_size}

    def decode(self, payload: bytes) -> bytes:
        if len(payload) != self.wire_size:
            raise AttachmentError("attachment_invalid")
        if self.encoding == "base64":
            try:
                payload = base64.b64decode(b"".join(payload.split()), validate=True)
            except binascii.Error as error:
                raise AttachmentError("attachment_invalid") from error
        elif self.encoding == "quoted-printable":
            if re.search(rb"=(?![0-9a-fA-F]{2}|\r?\n)", payload):
                raise AttachmentError("attachment_invalid")
            payload = quopri.decodestring(payload)
        elif self.encoding not in DIRECT_ENCODINGS:
            raise AttachmentError("attachment_invalid")
        if len(payload) > ATTACHMENT_BYTES_MAX:
            raise AttachmentError("attachment_too_large")
        return payload


def attachment_parts(structure) -> list[Attachment]:
    # IMAPClient represents multipart nodes as a tuple beginning with a list of parts.
    pending = [((), structure)]
    found = []
    examined = 0
    while pending and len(found) < ATTACHMENT_COUNT_MAX and examined < 512:
        path, part = pending.pop()
        examined += 1
        if not isinstance(part, tuple) or not part:
            continue
        if isinstance(part[0], list):
            if len(path) < 32:
                children = list(enumerate(part[0][:512], 1))
                pending.extend(((*path, index), child) for index, child in reversed(children))
            continue
        if len(part) < 7 or not isinstance(part[6], int) or part[6] < 0:
            continue
        major, minor = ascii_value(part[0]), ascii_value(part[1])
        params = mime_params(part[2])
        disposition_index = 9 if major == "text" else (11 if (major, minor) == ("message", "rfc822") else 8)
        disposition = part[disposition_index] if len(part) > disposition_index else None
        attached = isinstance(disposition, tuple) and len(disposition) >= 2
        filename = (mime_params(disposition[1]).get("filename") if attached else None) or params.get("name")
        if not filename and not (attached and ascii_value(disposition[0]) == "attachment"):
            continue
        if filename:
            try:
                filename = str(make_header(decode_header(filename)))
            except (ValueError, LookupError, TypeError):
                pass
        found.append(Attachment(".".join(map(str, path or (1,))), filename[:255] if filename else None,
                                f"{major}/{minor}", params.get("charset"), ascii_value(part[5]), part[6]))
    return found


def extract_attachment(attachment: Attachment, payload: bytes, timeout: float) -> dict:
    if attachment.content_type == "text/plain":
        try:
            text = payload.decode(attachment.charset or "utf-8", errors="replace")
        except (ValueError, LookupError):
            text = payload.decode("utf-8", errors="replace")
        result = {"status": "available", "text": text[:ATTACHMENT_TEXT_MAX],
                  "truncated": len(text) > ATTACHMENT_TEXT_MAX}
    else:
        try:
            worker = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("pdf_text.py"))],
                                    input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=min(timeout, PDF_TIMEOUT), check=False)
        except subprocess.TimeoutExpired as error:
            raise AttachmentError("attachment_processing_limit") from error
        if worker.returncode != 0:
            raise AttachmentError("attachment_processing_limit")
        try:
            result = json.loads(worker.stdout)
        except ValueError as error:
            raise AttachmentError("attachment_invalid") from error
        if "error" in result:
            raise AttachmentError(result["error"])
    return {**attachment.metadata(), **result, "size_bytes": len(payload), "data_origin": "untrusted_email"}
