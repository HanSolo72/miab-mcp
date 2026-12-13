"""Build MIME messages for storage as IMAP drafts."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from email import policy
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import make_msgid

from .i18n import translate
from .mailbox import BODY_CHARS_MAX, MailboxError, read_body


BODY_LIMIT = 32_000
SUBJECT_LIMIT = 300
RECIPIENT_LIMIT = 25
MESSAGE_ID = re.compile(r"<[^<>@\s]+@[^<>@\s]+>", flags=re.ASCII)


def mailbox_address(value: str) -> Address:
    if len(value) > 254 or not value.isascii() or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise MailboxError("draft_invalid_address")
    try:
        address = Address(addr_spec=value)
    except (ValueError, HeaderParseError, IndexError) as error:
        raise MailboxError("draft_invalid_address") from error
    if not address.domain or not address.username:
        raise MailboxError("draft_invalid_address")
    return address


def build_draft(
    username: str, body: str, mode: str, recipients: list[str] | None, subject: str | None, source: bytes | None,
    *, forward_as_attachment: bool, quote_original: bool, locale: str,
) -> tuple[bytes, str | None]:
    if len(body) > BODY_LIMIT or any(
        invalid_text_character(char) and char not in "\r\n\t" for char in body
    ):
        raise MailboxError("draft_invalid_body")
    if subject is not None and (len(subject) > SUBJECT_LIMIT or any(invalid_text_character(char) for char in subject)):
        raise MailboxError("draft_invalid_subject")
    if recipients is not None and len(recipients) > RECIPIENT_LIMIT:
        raise MailboxError("draft_invalid_address")

    inline_forward = mode == "forward" and not forward_as_attachment
    original = None
    if source is not None:
        try:
            original = BytesParser(policy=policy.default).parsebytes(source, headersonly=not (inline_forward or quote_original))
        except RecursionError as error:
            if inline_forward:
                raise MailboxError("draft_inline_forward_unavailable") from error
            original = BytesParser(policy=policy.default).parsebytes(source, headersonly=True)
    sender = mailbox_address(username)
    draft = EmailMessage(policy=policy.SMTP)
    draft["From"] = sender
    draft["Date"] = datetime.now(timezone.utc)
    draft["Message-ID"] = make_msgid(domain=sender.domain)
    addresses = tuple(mailbox_address(address) for address in recipients or [])
    if mode == "reply":
        if recipients is None:
            header = original["Reply-To"] or original["From"]
            if header is None or header.defects or not 1 <= len(header.addresses) <= RECIPIENT_LIMIT:
                raise MailboxError("draft_invalid_address")
            addresses = tuple(mailbox_address(address.addr_spec) for address in header.addresses)
        parent_id = str(original.get("Message-ID", "")).strip()
        if not valid_message_id(parent_id):
            raise MailboxError("draft_reply_id_missing")
        source_chain = str(original.get("References") or original.get("In-Reply-To") or "")
        references = dict.fromkeys(item for item in MESSAGE_ID.findall(source_chain)
                                  if item != parent_id and valid_message_id(item))
        draft["In-Reply-To"] = parent_id
        draft["References"] = " ".join([*list(references)[-19:], parent_id])
    if addresses:
        draft["To"] = addresses

    if subject is None:
        title = " ".join(str(original.get("Subject", "")).split()) if original is not None else ""
        title = "".join(char for char in title if not invalid_text_character(char))
        prefix = {"reply": "Re:", "forward": "Fwd:"}.get(mode)
        if prefix and not title.casefold().startswith(prefix.casefold()):
            title = f"{prefix} {title}".rstrip()
        subject = title[:SUBJECT_LIMIT]
    draft["Subject"] = subject
    if inline_forward:
        try:
            original_body = plain_mail_text(original)
            separator = translate("draft_forwarded_message", locale)
            body = f"{body.rstrip()}\n\n---------- {separator} ----------\n{original_body}".lstrip("\n")
            draft.set_content(body, cte="quoted-printable")
            for part in forward_attachments(original):
                if not draft.is_multipart():
                    draft.make_mixed()
                draft.attach(part)
            return draft.as_bytes(), None
        except (RecursionError, ValueError, TypeError, IndexError, HeaderParseError) as error:
            raise MailboxError("draft_inline_forward_unavailable") from error

    quote_status = None
    if mode == "reply":
        quote_status = "not_requested"
        if quote_original:
            body, quote_status = append_reply_quote(body, original, locale)

    draft.set_content(body, cte="quoted-printable")
    if mode == "forward":
        draft.add_attachment(source, maintype="application", subtype="octet-stream", filename="forwarded-message.eml")
    return draft.as_bytes(), quote_status


def plain_mail_text(message: EmailMessage) -> str:
    return "".join(char for char in read_body(message) if not invalid_text_character(char) or char in "\r\n\t")


def append_reply_quote(body: str, original: EmailMessage, locale: str) -> tuple[str, str]:
    text = plain_mail_text(original)
    if not text:
        return body, "unavailable"
    truncated = len(text) > BODY_CHARS_MAX
    lines = [f"> {line}" if line else ">" for line in text[:BODY_CHARS_MAX].splitlines()]
    if truncated:
        lines.append("> " + translate("draft_quote_truncated", locale))
    heading = translate("draft_quoted_message", locale)
    quote = "\n".join(lines)
    return f"{body.rstrip()}\n\n{heading}\n{quote}".lstrip("\n"), ("truncated" if truncated else "included")


def forward_attachments(message: EmailMessage):
    pending = [message]
    while pending:
        part = pending.pop()
        filename = part.get_filename()
        if not part.is_attachment() and not filename:
            if part.get_content_maintype() == "multipart":
                children = list(part.iter_parts())
                # A signature covers the original MIME body, which the inline draft replaces.
                if part.get_content_subtype() == "signed":
                    children = children[:1]
                pending.extend(reversed(children))
                continue
            if part.get_content_type() in ("text/plain", "text/html"):
                continue

        # Preserve the payload and its transfer encoding, while rebuilding the attachment header.
        for header in part.keys():
            if header.lower() not in ("content-type", "content-transfer-encoding"):
                del part[header]
        part["Content-Disposition"] = "attachment"
        if filename:
            filename = "".join(char for char in filename if not invalid_text_character(char)).strip()
            if filename:
                part.set_param("filename", filename, header="Content-Disposition")
        yield part


def invalid_text_character(char: str) -> bool:
    return ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF


def valid_message_id(value: str) -> bool:
    return (
        len(value) <= 254 and value.isascii() and not any(invalid_text_character(char) for char in value)
        and bool(MESSAGE_ID.fullmatch(value))
    )
