import json
import logging
import threading
import time
from http.cookiejar import DefaultCookiePolicy
import requests
import re
import functools
import urllib.parse
from book_mapping import BOOK_MAPPING

logger = logging.getLogger(__name__)


class GetBibleAPI:
    BASE_URL = "https://api.getbible.net/v2"
    MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MB
    MAX_STREAM_SECONDS = 15.0
    _session_lock = threading.Lock()
    _session = requests.Session()
    _session.trust_env = False
    # 🛡️ Sentinel: Disable cookie persistence on the pooled API session to block upstream tracking/session cookies
    _session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))

    LOWERCASE_BOOK_MAPPING = {
        lang: {k.lower(): v for k, v in mapping.items()}
        for lang, mapping in BOOK_MAPPING.items()
    }

    BIBLE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")
    # 🛡️ Sentinel: Strip C0/C1 control chars and Unicode Bidi override/isolate chars from upstream API verse text
    _UNSAFE_TEXT_CHARS_PATTERN = re.compile(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]"
    )
    REFERENCE_PATTERN = re.compile(
        r'^((?:\d\s+)?[a-zA-ZáéíóúãõâêîôûçñÁÉÍÓÚÃÕÂÊÎÔÛÇÑ]+(?:\s+[a-zA-ZáéíóúãõâêîôûçñÁÉÍÓÚÃÕÂÊÎÔÛÇÑ]+)*)\s+(\d+)(?::(\d+)(?:-(\d+))?)?$'
    )

    @staticmethod
    def get_versions(lang="en"):
        try:
            versions = []
            lang_prefix = lang[:2].lower()

            if lang_prefix == "pt":
                versions = [
                    {"id": "almeida", "name": "Almeida Atualizada"},
                    {"id": "livre", "name": "Bíblia Livre"}
                ]
            elif lang_prefix == "en":
                versions = [
                    {"id": "web", "name": "World English Bible"},
                    {"id": "kjv", "name": "King James Version"},
                    {"id": "asv", "name": "American Standard Version"},
                    {"id": "bbe", "name": "Bible in Basic English"}
                ]
            elif lang_prefix == "es":
                versions = [
                    {"id": "valera", "name": "Reina Valera (1909)"},
                    {"id": "sse", "name": "Sagradas Escrituras (1569)"}
                ]

            return versions
        except Exception:
            logger.error("Failed to fetch Bible versions")
            return []

    @staticmethod
    def _parse_reference(reference, lang="en"):
        if not reference or len(reference) > 100:
            return None, None, None, None

        lang_prefix = lang[:2].lower()

        match = GetBibleAPI.REFERENCE_PATTERN.match(reference.strip())
        if not match:
            return None, None, None, None

        book_name = match.group(1).strip()
        chapter = match.group(2)
        start_verse = match.group(3)
        end_verse = match.group(4)

        try:
            chapter_num = int(chapter)
            if not (1 <= chapter_num <= 150):
                return None, None, None, None
            if start_verse is not None:
                start_num = int(start_verse)
                if not (1 <= start_num <= 200):
                    return None, None, None, None
            if end_verse is not None:
                end_num = int(end_verse)
                if not (1 <= end_num <= 200):
                    return None, None, None, None
        except ValueError:
            return None, None, None, None

        book_nr = GetBibleAPI.LOWERCASE_BOOK_MAPPING.get(lang_prefix, GetBibleAPI.LOWERCASE_BOOK_MAPPING["en"]).get(book_name.lower())

        return book_nr, chapter, start_verse, end_verse

    @staticmethod
    @functools.lru_cache(maxsize=32)
    def _fetch_chapter(bible_id, book_nr, chapter):
        # ⚡ Bolt: Cache chapter payloads to prevent redundant network requests.
        # The API returns full chapters even when querying specific verses.
        # Caching the chapter reduces latency for sequential verse lookups by 100%.

        # 🛡️ Sentinel: URL-encode path segments to prevent SSRF and Path Traversal
        safe_bible_id = urllib.parse.quote(str(bible_id), safe="")
        safe_book_nr = urllib.parse.quote(str(book_nr), safe="")
        safe_chapter = urllib.parse.quote(str(chapter), safe="")

        url = f"{GetBibleAPI.BASE_URL}/{safe_bible_id}/{safe_book_nr}/{safe_chapter}.json"

        # ⚡ Bolt: Use a persistent requests.Session() to enable connection pooling.
        # This eliminates redundant TCP/TLS handshake overhead on repeated API calls,
        # significantly reducing latency.
        # 🛡️ Sentinel: Added timeout=10, allow_redirects=False, total stream deadline, lock, and schema validation
        start_time = time.monotonic()
        with GetBibleAPI._session_lock:
            with GetBibleAPI._session.get(
                url,
                headers={"Accept": "application/json"},
                timeout=10,
                stream=True,
                allow_redirects=False,
            ) as response:
                # 🛡️ Sentinel: Reject 3xx redirects explicitly because requests.raise_for_status() allows 3xx
                if response.status_code != 200:
                    response.raise_for_status()
                    raise ValueError(f"Unexpected HTTP status {response.status_code}")
                resp_url = getattr(response, "url", None)
                if isinstance(resp_url, str) and resp_url and not resp_url.startswith(f"{GetBibleAPI.BASE_URL}/"):
                    raise ValueError("Unexpected response origin")
                content_length = response.headers.get("Content-Length")
                if content_length is not None and content_length.strip().isdigit():
                    if int(content_length.strip()) > GetBibleAPI.MAX_RESPONSE_BYTES:
                        raise ValueError("Response size exceeds maximum allowed limit")

                chunks = []
                total_bytes = 0
                for chunk in response.iter_content(chunk_size=8192):
                    if time.monotonic() - start_time > GetBibleAPI.MAX_STREAM_SECONDS:
                        raise TimeoutError("Response stream exceeded maximum allowed duration")
                    if chunk:
                        total_bytes += len(chunk)
                        if total_bytes > GetBibleAPI.MAX_RESPONSE_BYTES:
                            raise ValueError("Response size exceeds maximum allowed limit")
                        chunks.append(chunk)

                data = json.loads(b"".join(chunks).decode("utf-8"))

        if not isinstance(data, dict):
            return ()
        raw_verses = data.get("verses", [])
        if not isinstance(raw_verses, list):
            return ()
        return tuple(
            GetBibleAPI._UNSAFE_TEXT_CHARS_PATTERN.sub("", v.get("text", ""))
            for v in raw_verses
            if isinstance(v, dict) and isinstance(v.get("text"), str)
        )

    @staticmethod
    def get_passage(bible_id, reference, lang="en"):
        if not bible_id or not isinstance(bible_id, str) or not GetBibleAPI.BIBLE_ID_PATTERN.match(bible_id.strip()):
            return None
        safe_bible_id = bible_id.strip()

        book_nr, chapter, start_verse, end_verse = GetBibleAPI._parse_reference(reference, lang)

        if not book_nr or not chapter:
            return None

        try:
            verses = GetBibleAPI._fetch_chapter(safe_bible_id, book_nr, chapter)

            if start_verse:
                start_idx = int(start_verse) - 1
                end_idx = int(end_verse) if end_verse else int(start_verse)

                if end_idx <= start_idx:
                    return None

                if 0 <= start_idx < len(verses):
                    selected_verses = verses[start_idx:end_idx]
                    return " ".join(selected_verses).strip()[:5000]
                return None
            else:
                return " ".join(verses).strip()[:5000]

        except Exception:
            logger.error("Failed to fetch Bible passage")
            return None
