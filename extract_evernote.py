#!/usr/bin/env python3
import argparse
import binascii
import inspect
import json
import mimetypes
import os
import re
import urllib.parse
import time
from datetime import datetime
from html.parser import HTMLParser

from requests_oauthlib import OAuth1Session
import thrift.protocol.TBinaryProtocol as TBinaryProtocol
import thrift.transport.THttpClient as THttpClient

import evernote.edam.userstore.UserStore as UserStore
import evernote.edam.notestore.NoteStore as NoteStore
from evernote.edam.notestore.ttypes import NoteFilter, NotesMetadataResultSpec


def sanitize_filename(name: str, max_len: int = 180) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip())
    if not safe:
        return "untitled"
    if len(safe) <= max_len:
        return safe
    return safe[: max_len].rstrip("_") or "untitled"


def ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)


def ms_to_iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.utcfromtimestamp(ms / 1000).isoformat() + "Z"


def note_to_dict(note):
    resources = []
    if note.resources:
        for res in note.resources:
            resources.append(
                {
                    "guid": res.guid,
                    "mime": res.mime,
                    "fileName": getattr(res.attributes, "fileName", None)
                    if res.attributes
                    else None,
                    "width": getattr(res.attributes, "width", None)
                    if res.attributes
                    else None,
                    "height": getattr(res.attributes, "height", None)
                    if res.attributes
                    else None,
                    "sourceURL": getattr(res.attributes, "sourceURL", None)
                    if res.attributes
                    else None,
                }
            )
    return {
        "guid": note.guid,
        "title": note.title,
        "created": ms_to_iso(note.created),
        "updated": ms_to_iso(note.updated),
        "notebookGuid": note.notebookGuid,
        "tagGuids": note.tagGuids,
        "resources": resources,
        "attributes": safe_jsonify(note.attributes.__dict__ if note.attributes else None),
    }


def safe_jsonify(value):
    if isinstance(value, dict):
        return {k: safe_jsonify(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe_jsonify(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "__dict__"):
        return safe_jsonify(value.__dict__)
    return str(value)


def resource_filename(res, index: int) -> str:
    file_name = None
    if res.attributes and res.attributes.fileName:
        file_name = sanitize_filename(res.attributes.fileName, max_len=80)
    if not file_name:
        ext = mimetypes.guess_extension(res.mime or "") or ""
        hash_hex = None
        if res.data and res.data.bodyHash:
            hash_hex = binascii.hexlify(res.data.bodyHash).decode("ascii")
        if hash_hex:
            file_name = f"resource_{index}_{hash_hex[:12]}{ext}"
        else:
            file_name = f"resource_{index}{ext}"
    return file_name


def resource_fallback_filename(res, index: int) -> str:
    ext = mimetypes.guess_extension(res.mime or "") or ""
    hash_hex = None
    if res.data and res.data.bodyHash:
        hash_hex = binascii.hexlify(res.data.bodyHash).decode("ascii")
    if hash_hex:
        return f"resource_{index}_{hash_hex[:12]}{ext}"
    return f"resource_{index}{ext}"


def render_frontmatter(note) -> str:
    tags = note.tagGuids or []
    lines = [
        "---",
        f"title: {note.title or ''}",
        f"guid: {note.guid}",
        f"created: {ms_to_iso(note.created) or ''}",
        f"updated: {ms_to_iso(note.updated) or ''}",
        f"notebook_guid: {note.notebookGuid or ''}",
        "tag_guids:",
    ]
    for tag in tags:
        lines.append(f"  - {tag}")
    lines.append("---")
    return "\n".join(lines)


class EnmlToMarkdown(HTMLParser):
    def __init__(self, resource_map: dict[str, tuple[str, str]]):
        super().__init__()
        self.resource_map = resource_map
        self.parts: list[str] = []
        self.link_href: str | None = None
        self.list_level = 0

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        if tag in {"br"}:
            self.parts.append("\n")
        elif tag in {"p", "div"}:
            self.parts.append("\n")
        elif tag in {"ul", "ol"}:
            self.list_level += 1
            self.parts.append("\n")
        elif tag == "li":
            indent = "  " * max(self.list_level - 1, 0)
            self.parts.append(f"\n{indent}- ")
        elif tag == "en-todo":
            checked = attrs_dict.get("checked") == "true"
            self.parts.append("[x] " if checked else "[ ] ")
        elif tag == "a":
            self.link_href = attrs_dict.get("href")
        elif tag == "en-media":
            self._handle_media(attrs_dict)

    def handle_endtag(self, tag):
        if tag in {"ul", "ol"}:
            self.list_level = max(self.list_level - 1, 0)
            self.parts.append("\n")
        elif tag == "a":
            self._close_link()

    def handle_data(self, data):
        if data:
            self.parts.append(data)

    def _handle_media(self, attrs_dict):
        hash_hex = attrs_dict.get("hash")
        if not hash_hex:
            return
        file_name, mime = self.resource_map.get(hash_hex, ("", ""))
        if not file_name:
            self.parts.append(f"\n[[resource:{hash_hex}]]\n")
            return
        rel_path = f"resources/{file_name}"
        if mime.startswith("image/"):
            self.parts.append(f"\n![{file_name}]({rel_path})\n")
        else:
            self.parts.append(f"\n[{file_name}]({rel_path})\n")

    def _close_link(self):
        if not self.link_href:
            return
        text = self._pop_recent_text()
        self.parts.append(f"[{text}]({self.link_href})")
        self.link_href = None

    def _pop_recent_text(self) -> str:
        text_parts = []
        while self.parts:
            last = self.parts.pop()
            if last.startswith("\n"):
                self.parts.append(last)
                break
            text_parts.append(last)
        return "".join(reversed(text_parts)).strip() or self.link_href or ""

    def get_markdown(self) -> str:
        md = "".join(self.parts)
        md = re.sub(r"\n{3,}", "\n\n", md)
        return md.strip() + "\n"


def enml_to_markdown(enml: str, resource_map: dict[str, tuple[str, str]]) -> str:
    if not enml:
        return ""
    cleaned = re.sub(r"^<\\?xml[^>]*>\\s*", "", enml.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"<!DOCTYPE[^>]*>\\s*", "", cleaned, flags=re.IGNORECASE)
    parser = EnmlToMarkdown(resource_map)
    parser.feed(cleaned)
    return parser.get_markdown()


def write_note(note, out_dir: str) -> None:
    ensure_dir(out_dir)

    resource_map = {}
    if note.resources:
        for i, res in enumerate(note.resources, start=1):
            if res.data and res.data.bodyHash:
                hash_hex = binascii.hexlify(res.data.bodyHash).decode("ascii")
                file_name = resource_filename(res, i)
                resource_map[hash_hex] = (file_name, res.mime or "")

    with open(os.path.join(out_dir, "note.enml"), "w", encoding="utf-8") as f:
        f.write(note.content or "")

    with open(os.path.join(out_dir, "note.md"), "w", encoding="utf-8") as f:
        frontmatter = render_frontmatter(note)
        body = enml_to_markdown(note.content or "", resource_map)
        f.write(frontmatter + "\n\n" + body)

    with open(os.path.join(out_dir, "note.json"), "w", encoding="utf-8") as f:
        json.dump(note_to_dict(note), f, ensure_ascii=True, indent=2)
        f.write("\n")

    if note.resources:
        res_dir = os.path.join(out_dir, "resources")
        ensure_dir(res_dir)
        for i, res in enumerate(note.resources, start=1):
            file_name = resource_filename(res, i)

            data = res.data.body if res.data else None
            if data is None:
                continue

            path = os.path.join(res_dir, file_name)
            try:
                with open(path, "wb") as f:
                    f.write(data)
            except OSError as exc:
                if exc.errno != 63:
                    raise
                fallback = resource_fallback_filename(res, i)
                with open(os.path.join(res_dir, fallback), "wb") as f:
                    f.write(data)


def load_existing_guids(base_dir: str) -> set[str]:
    guids: set[str] = set()
    if not os.path.isdir(base_dir):
        return guids
    for root, _, files in os.walk(base_dir):
        if "note.json" not in files:
            continue
        if "note.md" not in files:
            continue
        path = os.path.join(root, "note.json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            guid = data.get("guid")
            if not guid:
                continue
            resources = data.get("resources") or []
            if resources:
                res_dir = os.path.join(root, "resources")
                if not os.path.isdir(res_dir):
                    continue
                res_files = [
                    name for name in os.listdir(res_dir)
                    if os.path.isfile(os.path.join(res_dir, name))
                ]
                if not res_files:
                    continue
            guids.add(guid)
        except (OSError, json.JSONDecodeError):
            continue
    return guids


class Store:
    def __init__(self, token: str, client):
        self.token = token
        self.client = client

    def __getattr__(self, name):
        target = getattr(self.client, name)

        def wrapper(*args, **kwargs):
            params = list(inspect.signature(target).parameters.keys())
            if params and params[0] == "self":
                params = params[1:]
            if params and params[0] == "authenticationToken":
                if "authenticationToken" in kwargs:
                    return target(*args, **kwargs)
                return target(self.token, *args, **kwargs)
            return target(*args, **kwargs)

        return wrapper


def get_service_host(sandbox: bool) -> str:
    return "sandbox.evernote.com" if sandbox else "www.evernote.com"


def create_thrift_client(client_class, url: str):
    http_client = THttpClient.THttpClient(url)
    http_client.setCustomHeaders(
        {
            "User-Agent": "extract-evernote/1.0; Python"
        }
    )
    protocol = TBinaryProtocol.TBinaryProtocol(http_client)
    return client_class(protocol)


def get_note_store(token: str, sandbox: bool):
    host = get_service_host(sandbox)
    user_store_url = f"https://{host}/edam/user"
    user_store = create_thrift_client(UserStore.Client, user_store_url)
    while True:
        try:
            note_store_url = user_store.getNoteStoreUrl(token)
            break
        except Exception as exc:
            rate_limit = getattr(exc, "rateLimitDuration", None)
            if rate_limit:
                wait_seconds = int(rate_limit) + 1
                print(f"Rate limited. Sleeping {wait_seconds}s...")
                time.sleep(wait_seconds)
                user_store = create_thrift_client(UserStore.Client, user_store_url)
                continue
            raise
    note_store_client = create_thrift_client(NoteStore.Client, note_store_url)
    return Store(token, note_store_client)


def export_all_notes(token: str, output_dir: str, sandbox: bool, resume: bool) -> None:
    note_store = get_note_store(token, sandbox)

    notebooks = note_store.listNotebooks()
    print(f"Found {len(notebooks)} notebooks")

    for notebook in notebooks:
        nb_name = sanitize_filename(notebook.name or notebook.guid)
        nb_dir = os.path.join(output_dir, nb_name)
        ensure_dir(nb_dir)
        existing_guids = load_existing_guids(nb_dir) if resume else set()

        note_filter = NoteFilter(notebookGuid=notebook.guid)
        spec = NotesMetadataResultSpec(includeTitle=True)

        offset = 0
        page_size = 50
        total = None
        while True:
            while True:
                try:
                    result = note_store.findNotesMetadata(
                        note_filter, offset, page_size, spec
                    )
                    break
                except Exception as exc:
                    rate_limit = getattr(exc, "rateLimitDuration", None)
                    if rate_limit:
                        wait_seconds = int(rate_limit) + 1
                        print(f"Rate limited. Sleeping {wait_seconds}s...")
                        time.sleep(wait_seconds)
                        note_store = get_note_store(token, sandbox)
                        continue
                    raise
            if total is None:
                total = result.totalNotes
                print(f"Notebook '{notebook.name}': {total} notes")

            for meta in result.notes:
                if meta.guid in existing_guids:
                    continue
                retry = 0
                while True:
                    try:
                        note = note_store.getNote(meta.guid, True, True, False, False)
                        break
                    except Exception as exc:
                        rate_limit = getattr(exc, "rateLimitDuration", None)
                        if rate_limit:
                            wait_seconds = int(rate_limit) + 1
                            print(f"Rate limited. Sleeping {wait_seconds}s...")
                            time.sleep(wait_seconds)
                            continue
                        retry += 1
                        if retry <= 3:
                            wait_seconds = 5 * retry
                            print(f"Transient error. Retrying in {wait_seconds}s...")
                            time.sleep(wait_seconds)
                            note_store = get_note_store(token, sandbox)
                            continue
                        raise

                note_dir_name = sanitize_filename(
                    f"{note.title}_{note.guid[:8]}"
                )
                note_dir = os.path.join(nb_dir, note_dir_name)
                write_note(note, note_dir)

            offset += len(result.notes)
            if offset >= result.totalNotes:
                break


def oauth_flow(
    consumer_key: str, consumer_secret: str, sandbox: bool, callback_url: str
) -> str:
    host = get_service_host(sandbox)
    request_token_url = f"https://{host}/oauth"
    authorize_url = f"https://{host}/OAuth.action"
    access_token_url = f"https://{host}/oauth"

    oauth = OAuth1Session(
        consumer_key,
        client_secret=consumer_secret,
        signature_type="AUTH_HEADER",
    )
    request_url = (
        f"{request_token_url}?oauth_callback="
        f"{urllib.parse.quote(callback_url, safe='')}"
    )
    resp = oauth.get(request_url)
    resp.raise_for_status()
    request_token = dict(urllib.parse.parse_qsl(resp.text))
    token = request_token.get("oauth_token")
    secret = request_token.get("oauth_token_secret")
    if not token or token == "None" or not secret or secret == "None":
        raise SystemExit(f"Failed to get request token: {resp.text.strip()}")
    oauth = OAuth1Session(
        consumer_key,
        client_secret=consumer_secret,
        resource_owner_key=token,
        resource_owner_secret=secret,
        signature_type="AUTH_HEADER",
    )
    auth_url = oauth.authorization_url(authorize_url)

    print("Open this URL in your browser and authorize the app:")
    print(auth_url)
    print(
        "If you are redirected to a localhost URL, copy oauth_verifier from the"
        " address bar even if the page shows 404."
    )
    verifier = input("Enter the verifier code: ").strip()

    oauth = OAuth1Session(
        consumer_key,
        client_secret=consumer_secret,
        resource_owner_key=token,
        resource_owner_secret=secret,
        verifier=verifier,
        signature_type="AUTH_HEADER",
    )
    access_token = oauth.fetch_access_token(access_token_url)
    return access_token["oauth_token"]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export all Evernote notes via the Evernote API."
    )
    parser.add_argument(
        "--output",
        default="./evernote_export",
        help="Output directory",
    )
    parser.add_argument(
        "--sandbox",
        action="store_true",
        help="Use Evernote sandbox environment",
    )
    parser.add_argument(
        "--oauth",
        action="store_true",
        help="Run OAuth flow to get an access token",
    )
    parser.add_argument(
        "--oauth-callback",
        default=os.environ.get("EVERNOTE_OAUTH_CALLBACK", "https://localhost/"),
        help="OAuth callback URL (default: https://localhost/)",
    )
    parser.add_argument(
        "--no-resume",
        action="store_true",
        help="Disable resume (re-download all notes)",
    )
    args = parser.parse_args()

    if args.oauth:
        consumer_key = os.environ.get("EVERNOTE_CONSUMER_KEY")
        consumer_secret = os.environ.get("EVERNOTE_CONSUMER_SECRET")
        if not consumer_key or not consumer_secret:
            raise SystemExit("EVERNOTE_CONSUMER_KEY/SECRET are not set")
        token = oauth_flow(
            consumer_key, consumer_secret, args.sandbox, args.oauth_callback
        )
        print("Access token:")
        print(token)
        return

    token = os.environ.get("EVERNOTE_TOKEN")
    if not token:
        raise SystemExit("EVERNOTE_TOKEN is not set")

    export_all_notes(token, args.output, args.sandbox, not args.no_resume)


if __name__ == "__main__":
    main()
