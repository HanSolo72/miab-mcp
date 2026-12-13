"""IMAP operations on a single authorized account."""

from __future__ import annotations

import re
import ssl
import time
from collections import defaultdict
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from html.parser import HTMLParser
from itertools import islice

from imapclient import IMAPClient, imap_utf7
from imapclient.exceptions import IMAPClientError

from .attachments import ATTACHMENT_WIRE_MAX, SUPPORTED_TYPES, DIRECT_ENCODINGS, AttachmentError, attachment_parts, extract_attachment
from .pdf_text import ATTACHMENT_BYTES_MAX
from .settings import Account, Settings


PAGE_SIZE_MAX = 40
MATCH_LIMIT = 50_000
MESSAGE_BYTES_MAX = 2_000_000
BODY_CHARS_MAX = 8_000
DRAFT_HEADERS_MAX = 24_000
DRAFT_HEADERS_FETCH = f"BODY.PEEK[HEADER.FIELDS (FROM REPLY-TO SUBJECT MESSAGE-ID REFERENCES IN-REPLY-TO)]<0.{DRAFT_HEADERS_MAX}>"
HEADER_FETCH = "BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)]<0.4096>"


class MailboxError(Exception):
    """An error with a stable public code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class UIDIMAPClient(IMAPClient):
    def move_uid(self, uid: int, folder: str) -> tuple[int, int]:
        # A tagged OK alone can also mean that the source UID no longer existed.
        self._imap.response("COPYUID")
        reply = self.move([uid], folder)
        _, codes = self._imap.response("COPYUID")
        match = re.search(rb"\[COPYUID ([0-9]+ [0-9]+ [0-9]+)\]", reply or b"", re.I)
        responses = [match[1]] if match else []
        responses.extend(code for code in codes or () if isinstance(code, bytes))
        for code in responses:
            fields = re.fullmatch(rb"([1-9][0-9]*) ([1-9][0-9]*) ([1-9][0-9]*)", code)
            if fields and fields[2] == str(uid).encode("ascii"):
                return int(fields[1]), int(fields[3])
        raise MailboxError("move_uncertain")


@dataclass(frozen=True)
class MessageKey:
    folder: str
    uid_validity: int
    uid: int


@dataclass(frozen=True)
class SearchResult:
    keys: tuple[MessageKey, ...]
    folder_versions: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class Filters:
    folder: str | None = None
    sender: str | None = None
    subject: str | None = None
    since_days: int | None = None
    after_date: str | None = None
    before_date: str | None = None
    unread: bool | None = None
    body: str | None = None

    def criteria(self) -> list:
        criteria = ["UNDELETED"]
        for field, term in (("FROM", self.sender), ("SUBJECT", self.subject), ("BODY", self.body)):
            if term is not None:
                if not term or len(term) > 160 or any(ord(character) < 32 or ord(character) == 127 for character in term):
                    raise MailboxError("invalid_filter")
                criteria.extend((field, term))
        if self.since_days is not None and not 0 <= self.since_days <= 36_500:
            raise MailboxError("invalid_filter")
        if self.since_days and self.after_date:
            raise MailboxError("invalid_filter")
        try:
            after = date.fromisoformat(self.after_date) if self.after_date else None
            before = date.fromisoformat(self.before_date) if self.before_date else None
        except ValueError as error:
            raise MailboxError("invalid_filter") from error
        if self.since_days:
            after = datetime.now(timezone.utc).date() - timedelta(days=self.since_days)
        if after and before and after >= before:
            raise MailboxError("invalid_filter")
        if after:
            criteria.extend(("SINCE", after))
        if before:
            criteria.extend(("BEFORE", before))
        if self.unread is not None:
            criteria.append("UNSEEN" if self.unread else "SEEN")
        return criteria


class Mailbox:
    def __init__(self, account: Account, client: IMAPClient, deadline: float):
        self.account = account
        self.client = client
        self.deadline = deadline
        self._personal_folders: tuple[str, ...] | None = None
        self._namespaces = None

    @classmethod
    @contextmanager
    def connect(cls, settings: Settings, account: Account):
        deadline = time.monotonic() + 40
        client = UIDIMAPClient(settings.imap_host, port=993, ssl=True, ssl_context=ssl.create_default_context(), timeout=8)
        client.normalise_times = False
        try:
            client.login(account.username, account.password)
            yield cls(account, client, deadline)
        finally:
            with suppress(IMAPClientError, OSError):
                client.shutdown()

    def check_time(self) -> None:
        if time.monotonic() >= self.deadline:
            raise MailboxError("timed_out")

    def namespaces(self):
        if self._namespaces is None:
            self.check_time()
            self._namespaces = self.client.namespace()
        return self._namespaces

    def personal_folders(self) -> tuple[str, ...]:
        if self._personal_folders is None:
            personal, other, shared = self.namespaces()
            self.check_time()
            external = (other or ()) + (shared or ())
            self._personal_folders = tuple(dict.fromkeys(
                folder
                for flags, _, folder in self.client.list_folders()
                if not {b"\\noselect", b"\\nonexistent"}.intersection(flag.lower() for flag in flags)
                and namespace_match_length(folder, personal or ()) > namespace_match_length(folder, external)
            ))
        return self._personal_folders

    def allowed_folders(self) -> tuple[str, ...]:
        owned = self.personal_folders()
        return owned if self.account.folders is None else tuple(folder for folder in self.account.folders if folder in owned)

    def require_folder(self, folder: str) -> None:
        if folder not in self.allowed_folders():
            raise MailboxError("folder_denied")

    def select(self, folder: str, *, readonly: bool = True) -> dict:
        self.require_folder(folder)
        self.check_time()
        return self.client.select_folder(folder, readonly=readonly)

    def verify_folder(self, folder: str, expected_uid_validity: int, *, readonly: bool = True) -> None:
        if self.select(folder, readonly=readonly)[b"UIDVALIDITY"] != expected_uid_validity:
            raise MailboxError("mailbox_changed")

    def list_folders(self) -> list[dict]:
        folders = []
        for folder in self.allowed_folders():
            self.check_time()
            counts = self.client.folder_status(folder, ("MESSAGES", "UNSEEN"))
            folders.append({"folder": folder, "messages": counts[b"MESSAGES"], "unread": counts[b"UNSEEN"]})
        return folders

    def search(self, filters: Filters) -> SearchResult:
        criteria = filters.criteria()
        folders = (filters.folder,) if filters.folder is not None else self.allowed_folders()
        versions, ranked = [], []
        match_count = 0

        for folder in folders:
            info = self.select(folder)
            uid_validity = info[b"UIDVALIDITY"]
            versions.append((folder, uid_validity))
            uid_ceiling = info[b"UIDNEXT"] - 1
            if uid_ceiling < 1:
                continue
            self.check_time()
            matches = self.client.search(["UID", f"1:{uid_ceiling}", *criteria], charset="UTF-8")
            match_count += len(matches)
            if match_count > MATCH_LIMIT:
                raise MailboxError("search_too_broad")
            pending = iter(matches)
            while batch := list(islice(pending, 500)):
                self.check_time()
                for uid, data in self.client.fetch(batch, ["INTERNALDATE"]).items():
                    arrived_at = data[b"INTERNALDATE"]
                    if arrived_at.tzinfo is None:
                        arrived_at = arrived_at.replace(tzinfo=timezone.utc)
                    ranked.append((arrived_at, folder, uid, uid_validity))
        ranked.sort(reverse=True)
        return SearchResult(
            tuple(MessageKey(folder, uid_validity, uid) for _, folder, uid, uid_validity in ranked),
            tuple(versions),
        )

    def summaries(self, keys: tuple[MessageKey, ...], folder_versions: tuple[tuple[str, int], ...]) -> dict:
        grouped = defaultdict(list)
        for key in keys:
            grouped[key.folder].append(key.uid)
        summaries = {}
        for folder, uid_validity in folder_versions:
            self.verify_folder(folder, uid_validity)
            if folder not in grouped:
                continue
            self.check_time()
            for uid, data in self.client.fetch(grouped[folder], [HEADER_FETCH, "FLAGS", "INTERNALDATE"]).items():
                header = next((value for name, value in data.items() if name.startswith(b"BODY[HEADER.FIELDS")), b"")
                message = BytesParser(policy=policy.default).parsebytes(header, headersonly=True)
                summaries[MessageKey(folder, uid_validity, uid)] = {
                    **message_headers(message),
                    "folder": folder,
                    "received_at": data[b"INTERNALDATE"].isoformat(),
                    "unread": b"\\Seen" not in data[b"FLAGS"],
                }
        return summaries

    def get_message(self, key: MessageKey) -> dict:
        self.verify_folder(key.folder, key.uid_validity)
        self.check_time()
        data = self.client.fetch([key.uid], ["RFC822.SIZE", "FLAGS", "BODYSTRUCTURE"]).get(key.uid)
        if not data:
            raise MailboxError("message_missing")
        size = data[b"RFC822.SIZE"]
        attachments = [{**part.metadata(), "section": part.section} for part in attachment_parts(data.get(b"BODYSTRUCTURE"))]
        if size > MESSAGE_BYTES_MAX:
            versions = ((key.folder, key.uid_validity),)
            summary = self.summaries((key,), versions).get(key)
            if summary is None:
                raise MailboxError("message_missing")
            return {**summary, "size_bytes": size, "body_status": "message_too_large", "body": None, "attachments": attachments}

        self.check_time()
        fetched = self.client.fetch([key.uid], [f"BODY.PEEK[]<0.{MESSAGE_BYTES_MAX}>", "FLAGS"]).get(key.uid)
        if not fetched:
            raise MailboxError("message_missing")
        raw = next((value for name, value in fetched.items() if name.startswith(b"BODY[]")), None)
        if raw is None:
            raise MailboxError("message_missing")
        message = BytesParser(policy=policy.default).parsebytes(raw)
        body = read_body(message)
        return {
            **message_headers(message),
            "folder": key.folder,
            "unread": b"\\Seen" not in fetched[b"FLAGS"],
            "size_bytes": size,
            "body_status": "truncated" if len(body) > BODY_CHARS_MAX else "available",
            "body": body[:BODY_CHARS_MAX],
            "attachments": attachments,
        }

    def drafts_folder(self) -> str:
        return self.special_folder("Drafts", self.account.roundcube_drafts_folder)

    def sent_folder(self) -> str:
        return self.special_folder("Sent", self.account.roundcube_sent_folder)

    def special_folder(self, name: str, configured: str | None) -> str:
        personal = self.personal_folders()
        if name != "Drafts" and configured is None:
            raise MailboxError("roundcube_sent_folder_unavailable")
        if configured is not None:
            if configured not in personal and "&" in configured and configured.isascii():
                # Earlier plugins could store the original IMAP-encoded Roundcube preference.
                encoded = configured.encode("ascii")
                with suppress(UnicodeError):
                    decoded = imap_utf7.decode(encoded)
                    if imap_utf7.encode(decoded) == encoded:
                        configured = decoded
            if configured not in personal:
                raise MailboxError(f"roundcube_{name.lower()}_folder_unavailable")
            self.require_folder(configured)
            return configured
        self.check_time()
        special = {
            folder for flags, _, folder in self.client.list_folders()
            if folder in personal and b"\\drafts" in (flag.lower() for flag in flags)
        }
        namespaces, _, _ = self.namespaces()
        candidates = special or {prefix + "Drafts" for prefix, _ in namespaces if prefix + "Drafts" in personal}
        if len(candidates) != 1:
            raise MailboxError("drafts_folder_unavailable")
        folder = next(iter(candidates))
        self.require_folder(folder)
        return folder

    def draft_source(self, key: MessageKey, *, forward: bool, quote_original: bool) -> bytes:
        self.verify_folder(key.folder, key.uid_validity)
        size = None
        if forward or quote_original:
            self.check_time()
            info = self.client.fetch([key.uid], ["RFC822.SIZE"]).get(key.uid)
            if info is None:
                raise MailboxError("message_missing")
            size = info[b"RFC822.SIZE"]
            if size > MESSAGE_BYTES_MAX:
                if forward:
                    raise MailboxError("draft_source_too_large")
                size = None

        fetch = DRAFT_HEADERS_FETCH if size is None else f"BODY.PEEK[]<0.{MESSAGE_BYTES_MAX}>"
        prefix = b"BODY[HEADER.FIELDS" if size is None else b"BODY[]"
        self.check_time()
        data = self.client.fetch([key.uid], [fetch]).get(key.uid)
        if data is None:
            raise MailboxError("message_missing")
        raw = next((value for name, value in data.items() if name.startswith(prefix)), None)
        if not isinstance(raw, bytes) or (
            not raw.endswith((b"\r\n\r\n", b"\n\n")) if size is None else len(raw) != size
        ):
            raise MailboxError("draft_source_invalid")
        return raw

    def append_draft(self, folder: str, message: bytes) -> None:
        self.check_time()
        try:
            self.client.append(folder, message, flags=(b"\\Draft", b"\\Seen"))
        except (IMAPClientError, OSError) as error:
            raise MailboxError("draft_save_unconfirmed") from error

    def append_sent(self, folder: str, message: bytes) -> None:
        self.check_time()
        self.client.append(folder, message, flags=(b"\\Seen",))

    def read_attachment(self, key: MessageKey, section: str) -> dict:
        self.verify_folder(key.folder, key.uid_validity)
        self.check_time()
        data = self.client.fetch([key.uid], ["BODYSTRUCTURE"]).get(key.uid)
        if data is None:
            raise MailboxError("message_missing")
        part = next((item for item in attachment_parts(data.get(b"BODYSTRUCTURE")) if item.section == section), None)
        if part is None:
            raise AttachmentError("attachment_reference_invalid")
        if part.content_type not in SUPPORTED_TYPES:
            raise AttachmentError("attachment_type_unsupported")
        if part.wire_size > ATTACHMENT_WIRE_MAX or (
            part.encoding in DIRECT_ENCODINGS and part.wire_size > ATTACHMENT_BYTES_MAX
        ):
            raise AttachmentError("attachment_too_large")
        self.check_time()
        field = f"BODY.PEEK[{part.section}]<0.{part.wire_size + 1}>"
        fetched = self.client.fetch([key.uid], [field]).get(key.uid)
        if fetched is None:
            raise MailboxError("message_missing")
        wire = fetched.get(f"BODY[{part.section}]<0>".encode("ascii"))
        if not isinstance(wire, bytes):
            raise AttachmentError("attachment_invalid")
        payload = part.decode(wire)
        self.check_time()
        return extract_attachment(part, payload, self.deadline - time.monotonic())

    def move_message(self, key: MessageKey, destination: str) -> MessageKey:
        self.require_folder(key.folder)
        self.require_folder(destination)
        if destination == key.folder:
            raise MailboxError("move_same_folder")
        self.check_time()
        if not self.client.has_capability("MOVE") or not self.client.use_uid:
            raise MailboxError("move_unsupported")
        self.verify_folder(key.folder, key.uid_validity, readonly=False)
        self.check_time()
        if key.uid not in self.client.fetch([key.uid], ["UID"]):
            raise MailboxError("message_missing")
        self.check_time()
        try:
            uid_validity, uid = self.client.move_uid(key.uid, destination)
        except (IMAPClientError, OSError) as error:
            raise MailboxError("move_uncertain") from error
        return MessageKey(destination, uid_validity, uid)

    def set_read_status(self, key: MessageKey, read: bool) -> None:
        self.require_folder(key.folder)
        if not self.client.use_uid:
            raise MailboxError("read_status_unconfirmed")
        self.verify_folder(key.folder, key.uid_validity, readonly=False)
        self.check_time()
        store_flags = self.client.add_flags if read else self.client.remove_flags
        flags = store_flags([key.uid], [b"\\Seen"]).get(key.uid)
        if flags is None:
            self.check_time()
            result = self.client.fetch([key.uid], ["FLAGS"]).get(key.uid)
            if result is None:
                raise MailboxError("message_missing")
            flags = result[b"FLAGS"]
        if (b"\\Seen" in flags) != read:
            raise MailboxError("read_status_unconfirmed")

    def create_folder(self, name: str, parent: str | None) -> tuple[str, bool]:
        if not name or len(name) > 200 or name != name.strip() or any(ord(char) < 32 or ord(char) == 127 for char in name):
            raise MailboxError("invalid_folder_name")
        personal, other, shared = self.namespaces()
        if not personal:
            raise MailboxError("folder_creation_unavailable")
        if parent is None:
            parent = next((folder for folder in self.allowed_folders() if folder.casefold() == "inbox"), None)
            if parent is None:
                raise MailboxError("default_parent_unavailable")
        if parent == "":
            if self.account.folders is not None:
                raise MailboxError("folder_denied")
            prefix, delimiter = personal[0]
        else:
            self.require_folder(parent)
            _, delimiter = max(personal, key=lambda namespace: namespace_match_length(parent, (namespace,)))
            if not delimiter:
                raise MailboxError("folder_creation_unavailable")
            prefix = parent + delimiter
        if delimiter and delimiter in name:
            raise MailboxError("invalid_folder_name")

        folder = prefix + name
        if namespace_match_length(folder, personal) <= namespace_match_length(folder, (other or ()) + (shared or ())):
            raise MailboxError("folder_denied")
        if folder in self.personal_folders() or folder.casefold() == "inbox":
            raise MailboxError("folder_exists")
        self.check_time()
        self.client.create_folder(folder)
        self._personal_folders = None
        if folder not in self.personal_folders():
            raise MailboxError("folder_creation_unconfirmed")
        try:
            self.check_time()
            self.client.subscribe_folder(folder)
        except (MailboxError, IMAPClientError, OSError):
            return folder, False
        return folder, True


def namespace_match_length(folder: str, namespaces: tuple) -> int:
    return max((
        len(prefix) for prefix, separator in namespaces
        if folder.startswith(prefix)
        or (separator and prefix.endswith(separator) and folder == prefix[:-len(separator)])
    ), default=-1)


def message_headers(message: EmailMessage) -> dict[str, str]:
    headers = {}
    for header in ("from", "to", "subject", "date"):
        try:
            headers[header] = str(message.get(header, ""))[:1000]
        except (ValueError, LookupError, TypeError, IndexError):
            headers[header] = ""
    return headers


def read_body(message: EmailMessage) -> str:
    try:
        body_part = message.get_body(preferencelist=("plain", "html"))
    except (ValueError, LookupError, TypeError, IndexError):
        body_part = None
    if body_part is None:
        return ""
    payload = body_part.get_payload(decode=True) or b""
    try:
        body = payload.decode(body_part.get_content_charset() or "utf-8", errors="replace")
    except (ValueError, LookupError):
        body = payload.decode("utf-8", errors="replace")
    if body_part.get_content_type() == "text/html":
        parser = PlainTextParser()
        parser.feed(body)
        parser.close()
        body = "".join(parser.parts)
    return body.strip()


class PlainTextParser(HTMLParser):
    """Extract text without making requests or interpreting active content."""

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in {"script", "style"}:
            self.hidden += 1
        elif not self.hidden and tag in {"br", "p", "div", "li", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)
