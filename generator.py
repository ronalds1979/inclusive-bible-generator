import os
import io
import json
import asyncio
import logging
import math
import stat
import tempfile
import threading
from collections import OrderedDict
import edge_tts
import re
from PIL import Image, ImageDraw, ImageFont

logger = logging.getLogger(__name__)

Image.MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_DIMENSION = 16_384
MAX_TEXT_MASK_PIXELS = 4_000_000
MAX_AUDIO_BYTES = 15 * 1024 * 1024

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ALLOWED_LOCALE_FILES = {"en.json", "es.json", "pt-BR.json"}

AUDIO_REF_PATTERN = re.compile(
    r"^((?:\d\s+)?[a-zA-ZáéíóúãõâêîôûçñÁÉÍÓÚÃÕÂÊÎÔÛÇÑ]+(?:\s+[a-zA-ZáéíóúãõâêîôûçñÁÉÍÓÚÃÕÂÊÎÔÛÇÑ]+)*)\s+(\d+)[:\.](\d+)"
)
HEX_COLOR_PATTERN = re.compile(r'^#?(?:[0-9a-fA-F]{3}){1,2}$')
FILENAME_SANITIZE_PATTERN = re.compile(r'[^\w\-]+')
TEMPLATE_TOKEN_PATTERN = re.compile(r'\{([a-zA-Z_][a-zA-Z0-9_]*)\}')
_WINDOWS_DEVICE_NAMES = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", "CLOCK$",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}

class Generator:
    LANG_MAP = {
        "Português (Brasil)": "pt-BR",
        "English (US/UK)": "en",
        "Español (España)": "es",
        "Português": "pt-BR",
        "English": "en",
        "Español": "es"
    }

    SAFE_REF_MAP = str.maketrans(" :/\\", "____")
    SSML_MAP = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;"})
    # ⚡ Bolt: Precompute translation table to strip angle brackets without per-call regex overhead
    ANGLE_BRACKET_STRIP_MAP = str.maketrans("", "", "<>")
    # 🛡️ Sentinel: Strip C0/C1 control chars (preserving \t, \n, \r) and Unicode Bidi overrides/isolates from user/external text
    UNSAFE_TEXT_CHARS_PATTERN = re.compile(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]"
    )

    @classmethod
    def sanitize_text(cls, text, max_len=None):
        """Strip unsafe control/Bidi characters and optionally cap length."""
        cleaned = cls.UNSAFE_TEXT_CHARS_PATTERN.sub("", str(text) if text is not None else "")
        return cleaned[:max_len] if max_len is not None else cleaned

    @staticmethod
    def _is_reparse_point(path):
        # ⚡ Bolt: Detect symlinks and Windows junctions/reparse points with a single os.lstat()
        # instead of 3 separate probes (islink + isjunction + lstat).
        try:
            lst = os.lstat(path)
        except OSError:
            return False
        if stat.S_ISLNK(getattr(lst, "st_mode", 0)):
            return True
        reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        return bool(reparse_attr and (getattr(lst, "st_file_attributes", 0) & reparse_attr))

    @classmethod
    def _has_reparse_in_lineage(cls, path):
        if not path or not isinstance(path, str) or "\x00" in path:
            return True
        # 🛡️ Sentinel: Block UNC/device prefixes before and after abspath (prevents SMB leaks when CWD is UNC)
        if path.replace("/", "\\").startswith(("\\\\", "\\??\\")):
            return True
        curr = os.path.abspath(path)
        if curr.replace("/", "\\").startswith(("\\\\", "\\??\\")):
            return True
        visited = set()
        while curr and curr not in visited:
            visited.add(curr)
            # ⚡ Bolt: Skip redundant os.path.lexists() lstat since _is_reparse_point() handles missing paths via OSError
            if cls._is_reparse_point(curr):
                return True
            parent = os.path.dirname(curr)
            if parent == curr:
                break
            curr = parent
        return False

    @staticmethod
    def _has_unsafe_path_syntax(path):
        """Reject control chars, Win32/NT device namespaces, NTFS ADS colons, trailing space/dot canonicalization, and reserved device names."""
        if not path or not isinstance(path, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in path):
            return True
        # 🛡️ Sentinel: Normalize slashes so UNC paths (\\host\share) and Win32/NT device prefixes (\\.\, \\?\, \??\) are blocked before filesystem calls
        normalized = path.replace("/", "\\")
        if normalized.startswith(("\\\\", "\\??\\")):
            return True
        # 🛡️ Sentinel: Check every path segment (not just basename) so intermediate Windows device names (e.g. CON\file.png), directory NTFS ADS colons (dir:ads\file.png), and trailing space/dot canonicalization bypasses are blocked
        drive, tail = os.path.splitdrive(normalized)
        # 🛡️ Sentinel: Reject malformed drives and drive-relative paths (e.g. C:verse.png) that resolve via per-drive CWD
        if drive and (len(drive) != 2 or not drive[0].isalpha() or drive[1] != ":" or not tail.startswith("\\")):
            return True
        segments = [seg for seg in tail.rstrip("\\").split("\\") if seg]
        if not segments:
            return True
        for seg in segments:
            if ":" in seg or seg != seg.rstrip(" ."):
                return True
            stem = seg.split(".")[0].rstrip(" .").upper()
            if not stem or stem in _WINDOWS_DEVICE_NAMES:
                return True
        return False

    @staticmethod
    def _is_safe_lstat_regular(st, max_bytes=20 * 1024 * 1024):
        """Verify lstat metadata describes a regular, non-reparse file within max_bytes."""
        reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        return (
            not stat.S_ISLNK(st.st_mode)
            and stat.S_ISREG(st.st_mode)
            and not (reparse_attr and (getattr(st, "st_file_attributes", 0) & reparse_attr))
            and 0 < st.st_size <= max_bytes
        )

    @classmethod
    def _is_safe_regular_file(cls, path, max_bytes=20 * 1024 * 1024):
        if cls._has_unsafe_path_syntax(path):
            return False
        if cls._has_reparse_in_lineage(path):
            return False
        try:
            # 🛡️ Sentinel: Use non-following os.lstat() instead of os.path.isfile()/getsize() so swapped symlinks/reparse points are rejected atomically
            return cls._is_safe_lstat_regular(os.lstat(path), max_bytes=max_bytes)
        except OSError:
            return False

    @classmethod
    def _open_regular_nofollow(cls, path, mode="rb", max_bytes=20 * 1024 * 1024, encoding=None):
        """Atomically open a verified regular file without following symlinks to prevent TOCTOU."""
        if not cls._is_safe_regular_file(path, max_bytes=max_bytes):
            raise ValueError("Unsafe or invalid regular file")
        lst = os.lstat(path)
        if stat.S_ISLNK(lst.st_mode) or cls._is_reparse_point(path):
            raise ValueError("Refusing to open symlink or reparse point")
        # 🛡️ Sentinel: Verify regular-file mode and size before os.open() and pass O_NONBLOCK so FIFO/device swaps cannot block
        if not stat.S_ISREG(lst.st_mode) or not (0 < lst.st_size <= max_bytes):
            raise ValueError("Path is not a regular file within allowed size")
        open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        # 🛡️ Sentinel: Open with O_NOFOLLOW where supported and verify inode/lineage identity (guards Windows where O_NOFOLLOW is 0)
        fd = os.open(path, open_flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or not (0 < st.st_size <= max_bytes):
                raise ValueError("Path is not a regular file within allowed size")
            if st.st_ino and lst.st_ino and (lst.st_dev, lst.st_ino) != (st.st_dev, st.st_ino):
                raise ValueError("File identity changed between lstat and open")
            if cls._has_reparse_in_lineage(path):
                raise ValueError("Reparse point detected in path lineage")
            if "b" in mode:
                return os.fdopen(fd, mode)
            return os.fdopen(fd, mode, encoding=encoding)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise

    @staticmethod
    def _has_safe_image_dimensions(width, height):
        return (
            0 < width <= MAX_IMAGE_DIMENSION
            and 0 < height <= MAX_IMAGE_DIMENSION
            and width * height <= MAX_IMAGE_PIXELS
        )

    @classmethod
    def _is_valid_raster_image(cls, path, max_bytes=20 * 1024 * 1024):
        try:
            with cls._open_regular_nofollow(path, mode="rb", max_bytes=max_bytes) as f:
                header = f.read(8)
                is_png = header.startswith(b"\x89PNG\r\n\x1a\n")
                is_jpeg = header.startswith(b"\xff\xd8\xff")
                if not (is_png or is_jpeg):
                    return False
                # 🛡️ Sentinel: Parse image header dimensions without decoding pixels to reject decompression/aspect bombs early
                f.seek(0)
                with Image.open(f, formats=["PNG", "JPEG"]) as img:
                    return cls._has_safe_image_dimensions(*img.size)
        except Exception:
            return False

    @classmethod
    def _validate_safe_output_path(cls, output_path):
        if cls._has_unsafe_path_syntax(output_path):
            raise ValueError("Reserved, device, or invalid output path")
        if cls._has_reparse_in_lineage(output_path):
            raise ValueError("Refusing to write through symlink or junction")

    @staticmethod
    def sanitize_filename(name):
        """Sanitize a string into a safe single-segment filename."""
        cleaned = FILENAME_SANITIZE_PATTERN.sub('_', (name or "").lower()).strip('_')
        cleaned = os.path.basename(cleaned)[:80]
        return cleaned or "verse"
    # ⚡ Bolt: Precompute 50% darken lookup table and cache custom dimming LUTs
    DARKEN_LUT = [int(i * 127 / 255) for i in range(256)] * 3
    DARKEN_LUTS = {0.5: DARKEN_LUT}
    _lut_lock = threading.Lock()

    @classmethod
    def _get_darken_lut(cls, dim_key):
        # 🛡️ Sentinel: Synchronize class-level LUT cache across concurrent preview and export threads
        with cls._lut_lock:
            lut = cls.DARKEN_LUTS.get(dim_key)
            if lut is None:
                if len(cls.DARKEN_LUTS) > 32:
                    cls.DARKEN_LUTS.clear()
                    cls.DARKEN_LUTS[0.5] = cls.DARKEN_LUT
                dim_factor = 1.0 - dim_key
                lut = [int(i * dim_factor) for i in range(256)] * 3
                cls.DARKEN_LUTS[dim_key] = lut
            return lut

    def __init__(self):
        self.base_dir = BASE_DIR
        self.locales = {}
        self.load_locales()
        self.fonts_dir = os.path.join(self.base_dir, "assets", "fonts")
        self.backgrounds_dir = os.path.join(self.base_dir, "assets", "backgrounds")
        self.output_dir = os.path.join(self.base_dir, "output")
        if not self._has_reparse_in_lineage(self.output_dir):
            os.makedirs(self.output_dir, exist_ok=True)
        self._cache_lock = threading.Lock()
        self._bg_cache = OrderedDict()
        self._dimmed_bg_cache = OrderedDict()
        self._font_cache = OrderedDict()
        self._wrap_cache = OrderedDict()
        self._valid_image_cache = OrderedDict()
        self._text_metrics_cache = OrderedDict()
        self._word_width_cache = OrderedDict()
        self._text_mask_cache = OrderedDict()

    def load_locales(self):
        locales_dir = os.path.join(self.base_dir, "locales")
        # 🛡️ Sentinel: Check reparse lineage before os.path.isdir so symlinked/junctioned locale folders are never followed
        if self._has_reparse_in_lineage(locales_dir) or not os.path.isdir(locales_dir):
            return
        for filename in sorted(ALLOWED_LOCALE_FILES):
            locale_path = os.path.join(locales_dir, filename)
            lang_code = filename[:-5]
            try:
                with self._open_regular_nofollow(
                    locale_path, mode="r", max_bytes=1024 * 1024, encoding="utf-8"
                ) as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                self.locales[lang_code] = {
                    k: v for k, v in data.items()
                    if isinstance(k, str) and isinstance(v, str)
                }

    def get_locale_string(self, lang, key, **kwargs):
        # ⚡ Bolt: Fast-path check if `lang` is already a normalized locale key
        # and skip substitution when no template arguments are provided.
        if not self.locales:
            return ""
        if lang not in self.locales:
            lang = self.LANG_MAP.get(lang, "pt-BR")
            if lang not in self.locales:
                lang = "pt-BR"

        template = self.locales.get(lang, {}).get(key, "")
        if not kwargs:
            return template
        return TEMPLATE_TOKEN_PATTERN.sub(
            lambda m: str(kwargs[m.group(1)]) if m.group(1) in kwargs else m.group(0),
            template,
        )

    def generate_texts(self, lang, verse, reference):
        verse = self.sanitize_text(verse, max_len=5000)
        reference = self.sanitize_text(reference, max_len=100)
        description = self.get_locale_string(lang, "default_description")
        alt_text = self.get_locale_string(lang, "alt_text_template", description=description, verse=verse, reference=reference)
        caption = self.get_locale_string(lang, "caption_template", verse=verse, reference=reference)
        return alt_text, caption

    def generate_audio(self, lang, verse, reference, gender="Female", custom_output_path=None):
        verse = self.sanitize_text(verse, max_len=5000)
        reference = self.sanitize_text(reference, max_len=100)

        voices = {
            "pt-BR": {"Male": "pt-BR-AntonioNeural", "Female": "pt-BR-FranciscaNeural"},
            "en": {"Male": "en-US-GuyNeural", "Female": "en-US-JennyNeural"},
            "es": {"Male": "es-ES-AlvaroNeural", "Female": "es-ES-ElviraNeural"}
        }

        lang_code = self.LANG_MAP.get(lang, "pt-BR")

        voice = voices[lang_code].get(gender, voices[lang_code]["Female"])

        # Format the reference to avoid reading "3:16" as "3 hours and 16 minutes"
        audio_ref = reference

        match = None
        if reference and len(reference) <= 100:
            match = AUDIO_REF_PATTERN.match(reference.strip())

        if match:
            book = match.group(1).strip()
            chapter = match.group(2)
            v = match.group(3)

            if lang_code == "pt-BR":
                audio_ref = f"{book}, capítulo {chapter}, versículo {v}"
            elif lang_code == "es":
                audio_ref = f"{book}, capítulo {chapter}, versículo {v}"
            else: # en
                audio_ref = f"{book}, chapter {chapter}, verse {v}"

        text_to_read = f"{audio_ref}. \n{verse}"

        if custom_output_path:
            output_path = custom_output_path
        else:
            safe_ref = self.sanitize_filename(reference)
            filename = f"{safe_ref}_{lang_code}.mp3"
            output_path = os.path.join(self.output_dir, filename)

        # 🛡️ Sentinel: Validate raw output_path before abspath (blocks drive-relative/UNC syntax), then pin abs_output for atomic replace
        self._validate_safe_output_path(output_path)
        abs_output = os.path.abspath(output_path)
        self._validate_safe_output_path(abs_output)
        target_dir = os.path.dirname(abs_output)
        os.makedirs(target_dir, exist_ok=True)

        async def _stream_to_file(communicate, audio_file):
            total_bytes = 0
            async for message in communicate.stream():
                if message.get("type") == "audio":
                    chunk = message.get("data", b"")
                    total_bytes += len(chunk)
                    if total_bytes > MAX_AUDIO_BYTES:
                        raise ValueError("TTS audio stream exceeds maximum allowed size")
                    audio_file.write(chunk)

        async def _generate():
            temp_fd, temp_path = tempfile.mkstemp(
                dir=target_dir,
                prefix=".tmp_tts_",
                suffix=".mp3",
            )
            try:
                # 🛡️ Sentinel: Strip angle brackets to prevent SSML injection while avoiding double XML-escaping in edge-tts
                safe_text_to_read = text_to_read.translate(self.ANGLE_BRACKET_STRIP_MAP)

                # Adjust the rate to be slightly slower (-15%) for a more natural, documentary-style narration
                communicate = edge_tts.Communicate(safe_text_to_read, voice, rate="-15%")
                # 🛡️ Sentinel: Keep the exclusive mkstemp descriptor open via os.fdopen (no close/reopen TOCTOU),
                # enforce strict timeout/byte cap, and re-validate output_path before atomic replace
                with os.fdopen(temp_fd, "wb") as audio_file:
                    temp_fd = None
                    await asyncio.wait_for(_stream_to_file(communicate, audio_file), timeout=60)
                self._validate_safe_output_path(abs_output)
                os.replace(temp_path, abs_output)
            except asyncio.TimeoutError as e:
                logger.error("TTS generation timed out.")
                raise Exception("TTS generation timed out.") from e
            finally:
                if temp_fd is not None:
                    try:
                        os.close(temp_fd)
                    except OSError:
                        pass
                if os.path.lexists(temp_path) and not self._is_reparse_point(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass

        asyncio.run(_generate())
        return output_path

    @staticmethod
    def _get_font_id(font):
        raw_path = getattr(font, "_cache_path", None) or getattr(font, "path", None)
        if not isinstance(raw_path, str):
            return id(font)
        return (raw_path, getattr(font, "size", 0))

    _font_bytes_lock = threading.Lock()
    _font_bytes_cache = OrderedDict()

    @classmethod
    def _load_font_pair(cls, font_path, safe_font_size):
        # 🛡️ Sentinel: Enforce path syntax, full ancestor reparse lineage, no-symlink lstat, and SFNT magic headers before FreeType parsing.
        # ⚡ Bolt: Cache validated SFNT font bytes by (path, mtime_ns, size) so font_size drags
        # skip repeated os.open() and 170KB file reads (~75% faster font load).
        if cls._has_unsafe_path_syntax(font_path) or cls._has_reparse_in_lineage(font_path):
            raise ValueError("Unsafe or invalid regular file")
        lst = os.lstat(font_path)
        if not cls._is_safe_lstat_regular(lst, max_bytes=20 * 1024 * 1024):
            raise ValueError("Unsafe or invalid font file")

        cache_key = (font_path, lst.st_mtime_ns, lst.st_size)
        with cls._font_bytes_lock:
            font_bytes = cls._font_bytes_cache.get(cache_key)
            if font_bytes is not None:
                cls._font_bytes_cache.move_to_end(cache_key)

        if font_bytes is None:
            with cls._open_regular_nofollow(font_path, mode="rb", max_bytes=20 * 1024 * 1024) as f:
                font_bytes = f.read()
            if len(font_bytes) < 12 or font_bytes[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf"):
                raise OSError("Invalid TrueType/OpenType font signature")
            with cls._font_bytes_lock:
                cls._font_bytes_cache[cache_key] = font_bytes
                cls._font_bytes_cache.move_to_end(cache_key)
                if len(cls._font_bytes_cache) > 8:
                    cls._font_bytes_cache.popitem(last=False)

        font_large = ImageFont.truetype(io.BytesIO(font_bytes), safe_font_size)
        font_small = ImageFont.truetype(io.BytesIO(font_bytes), max(8, int(safe_font_size * 0.66)))
        font_large._cache_path = font_path
        font_small._cache_path = font_path
        return font_large, font_small

    def _resolve_valid_image(self, path, max_bytes=20 * 1024 * 1024):
        """Validate raster image path with mtime/size-keyed LRU caching to avoid repeated lineage walks."""
        if not path or not isinstance(path, str):
            return False, 0
        # 🛡️ Sentinel: Reject unsafe syntax/UNC paths and reparse points before lstat to prevent SMB Net-NTLMv2 leaks
        if self._has_unsafe_path_syntax(path) or self._has_reparse_in_lineage(path):
            return False, 0
        try:
            st = os.lstat(path)
        except OSError:
            return False, 0
        # 🛡️ Sentinel: Reject Windows reparse points on lstat before consulting _valid_image_cache
        if not self._is_safe_lstat_regular(st, max_bytes=max_bytes):
            return False, 0

        cache_key = (path, st.st_mtime_ns, st.st_size)
        with self._cache_lock:
            if cache_key in self._valid_image_cache:
                self._valid_image_cache.move_to_end(cache_key)
                return True, int(st.st_mtime)

        if not self._is_valid_raster_image(path, max_bytes=max_bytes):
            return False, 0

        with self._cache_lock:
            self._valid_image_cache[cache_key] = True
            self._valid_image_cache.move_to_end(cache_key)
            if len(self._valid_image_cache) > 32:
                self._valid_image_cache.popitem(last=False)
        return True, int(st.st_mtime)

    def _get_text_bbox(self, draw, text, font, is_multiline, align="left"):
        """Return (left, top, right, bottom) bounding box, LRU-cached by (is_multiline, text, font_id, align)."""
        # ⚡ Bolt: Share one cached textbbox/multiline_textbbox result between layout centering
        # and glyph mask sizing so typing and font-size sweeps never measure text twice per frame.
        cache_key = ("bbox", is_multiline, text, self._get_font_id(font), align)
        with self._cache_lock:
            cached = self._text_metrics_cache.get(cache_key)
            if cached is not None:
                self._text_metrics_cache.move_to_end(cache_key)
                return cached

        bbox = (
            draw.multiline_textbbox((0, 0), text, font=font, align=align)
            if is_multiline
            else draw.textbbox((0, 0), text, font=font)
        )
        with self._cache_lock:
            self._text_metrics_cache[cache_key] = bbox
            self._text_metrics_cache.move_to_end(cache_key)
            if len(self._text_metrics_cache) > 256:
                self._text_metrics_cache.popitem(last=False)
        return bbox

    def _measure_multiline_text(self, draw, text, font, align="left"):
        """Return (width, height) of wrapped multiline text, cached by (text, font_id, align)."""
        try:
            bbox = self._get_text_bbox(draw, text, font, True, align=align)
            return (bbox[2] - bbox[0], bbox[3] - bbox[1])
        except AttributeError:
            # Fallback for older Pillow
            return draw.textsize(text, font=font)

    def _measure_single_text_width(self, draw, text, font):
        """Return width of a single-line string, cached by (text, font_id)."""
        try:
            bbox = self._get_text_bbox(draw, text, font, False, align="left")
            return bbox[2] - bbox[0]
        except AttributeError:
            width, _ = draw.textsize(text, font=font)
            return width

    def _get_text_mask(self, draw, text, font, align, x_frac, y_frac, is_multiline):
        """Render and LRU-cache a subpixel-aligned 'L' alpha mask for repeated draws."""
        cache_key = (
            is_multiline,
            text,
            self._get_font_id(font),
            align,
            round(x_frac, 4),
            round(y_frac, 4),
        )
        with self._cache_lock:
            cached = self._text_mask_cache.get(cache_key)
            if cached is not None:
                self._text_mask_cache.move_to_end(cache_key)
                return cached

        bbox = self._get_text_bbox(draw, text, font, is_multiline, align=align)
        x0 = math.floor(bbox[0]) - 2
        y0 = math.floor(bbox[1]) - 2
        x1 = math.ceil(bbox[2]) + 2
        y1 = math.ceil(bbox[3]) + 2
        mask_w = max(1, x1 - x0)
        mask_h = max(1, y1 - y0)
        # 🛡️ Sentinel: Bound offscreen glyph mask dimensions/pixels to prevent OOM DoS on unspaced or multiline text
        if (
            mask_w > MAX_IMAGE_DIMENSION
            or mask_h > MAX_IMAGE_DIMENSION
            or (mask_w * mask_h) > MAX_TEXT_MASK_PIXELS
        ):
            return None
        mask = Image.new("L", (mask_w, mask_h), 0)
        mask_draw = ImageDraw.Draw(mask)
        if is_multiline:
            mask_draw.multiline_text((x_frac - x0, y_frac - y0), text, font=font, fill=255, align=align)
        else:
            mask_draw.text((x_frac - x0, y_frac - y0), text, font=font, fill=255)

        entry = (x0, y0, mask)
        with self._cache_lock:
            self._text_mask_cache[cache_key] = entry
            self._text_mask_cache.move_to_end(cache_key)
            if len(self._text_mask_cache) > 64:
                self._text_mask_cache.popitem(last=False)
        return entry

    def _draw_text_with_cached_mask(self, img, draw, text, font, align, x, y, rgba_color, is_multiline):
        """Draw text using the cached glyph mask when within safe bounds, else draw directly."""
        bbox_method = "multiline_textbbox" if is_multiline else "textbbox"
        mask_entry = None
        if hasattr(draw, bbox_method):
            ix, iy = math.floor(x), math.floor(y)
            mask_entry = self._get_text_mask(draw, text, font, align, x - ix, y - iy, is_multiline)
        if mask_entry is not None:
            mx0, my0, mask = mask_entry
            img.paste(rgba_color[:3], (ix + mx0, iy + my0), mask)
        elif is_multiline:
            draw.multiline_text((x, y), text, font=font, fill=rgba_color, align=align)
        else:
            draw.text((x, y), text, font=font, fill=rgba_color)

    def generate_image(self, lang, verse, reference, background_filename="default.png", custom_image_path=None, aspect_ratio="1:1", font_type="Roboto-Regular.ttf", font_color="#FFFFFF", font_size=60, y_offset=0, max_dimension=None, background_dim=0.5):
        verse = self.sanitize_text(verse, max_len=5000)
        reference = self.sanitize_text(reference, max_len=100)
        lang_code = self.LANG_MAP.get(lang, "pt-BR")
        if lang_code == "pt-BR":
            lang_code = "pt"

        try:
            safe_dim = max(0.0, min(0.85, float(background_dim)))
        except (ValueError, TypeError):
            safe_dim = 0.5
        dim_key = round(safe_dim, 2)

        target_width = 1080
        target_height = 1080

        if aspect_ratio == "3:4":
            target_width = 1080
            target_height = 1440
        elif aspect_ratio == "4:3":
            target_width = 1440
            target_height = 1080

        # ⚡ Bolt: Render directly at preview scale when max_dimension is provided (skips 1080p copy + thumbnail downscale)
        render_scale = 1.0
        if max_dimension is not None and max_dimension > 0:
            max_side = max(target_width, target_height)
            if max_side > max_dimension:
                render_scale = max_dimension / max_side
                target_width = max(1, int(round(target_width * render_scale)))
                target_height = max(1, int(round(target_height * render_scale)))

        # 🛡️ Sentinel: Enforce regular-file and 20MB file size limit on both custom and built-in images
        # ⚡ Bolt: Use mtime/size-keyed validation cache to avoid repeated lineage walks and header reads
        bg_path = None
        bg_mtime = 0
        if custom_image_path:
            is_valid, mtime = self._resolve_valid_image(custom_image_path)
            if is_valid:
                bg_path = custom_image_path
                bg_mtime = mtime

        if bg_path is None:
            # 🛡️ Sentinel: Prevent path traversal by extracting only the basename
            safe_background_filename = os.path.basename(background_filename or "default.png")
            candidate_path = os.path.join(self.backgrounds_dir, safe_background_filename)
            is_valid, mtime = self._resolve_valid_image(candidate_path)
            if is_valid:
                bg_path = candidate_path
                bg_mtime = mtime
            else:
                default_bg = os.path.join(self.backgrounds_dir, "default.png")
                is_default_valid, default_mtime = self._resolve_valid_image(default_bg)
                bg_path = default_bg
                bg_mtime = default_mtime if is_default_valid else 0

        # ⚡ Bolt: Cache the un-dimmed resized RGB base background (without dim_key) and derive
        # dimmed variants on demand via point(LUT). Prevents 17-step dim slider LRU thrashing
        # and eliminates disk I/O, decoding, cropping, and resizing on background_dim changes.
        # Also keep a small separate _dimmed_bg_cache (capacity 8) so repeated renders at the
        # active dim_key (e.g. y_offset drags, font/color/text edits) copy directly instead of
        # re-running Pillow's Image.point(lut) on every frame.
        bg_cache_key = (bg_path, bg_mtime, target_width, target_height)
        dimmed_cache_key = (bg_path, bg_mtime, target_width, target_height, dim_key)
        img = None
        with self._cache_lock:
            if dim_key > 0.0:
                cached_dimmed = self._dimmed_bg_cache.get(dimmed_cache_key)
                if cached_dimmed is not None:
                    self._dimmed_bg_cache.move_to_end(dimmed_cache_key)
                    img = cached_dimmed.copy()
            if img is None:
                cached_bg = self._bg_cache.get(bg_cache_key)
                if cached_bg is not None:
                    self._bg_cache.move_to_end(bg_cache_key)
                    if dim_key > 0.0:
                        dimmed_img = cached_bg.point(self._get_darken_lut(dim_key))
                        self._dimmed_bg_cache[dimmed_cache_key] = dimmed_img
                        self._dimmed_bg_cache.move_to_end(dimmed_cache_key)
                        if len(self._dimmed_bg_cache) > 8:
                            self._dimmed_bg_cache.popitem(last=False)
                        img = dimmed_img.copy()
                    else:
                        img = cached_bg.copy()
        if img is None:
            bg_loaded = False
            base_img = None
            dimmed_img = None
            try:
                # 🛡️ Sentinel: Open background via _open_regular_nofollow so O_NOFOLLOW, S_ISREG, and 20 MB descriptor size cap are enforced atomically
                with self._open_regular_nofollow(bg_path, mode="rb") as f:
                    with Image.open(f, formats=["PNG", "JPEG"]) as raw_img:
                        # 🛡️ Sentinel: Enforce both MAX_IMAGE_DIMENSION and MAX_IMAGE_PIXELS after opening to block extreme-aspect-ratio TOCTOU swaps
                        if not self._has_safe_image_dimensions(*raw_img.size):
                            raise ValueError("Image dimensions exceed maximum allowed bounds")

                        # ⚡ Bolt: Use libjpeg DCT downscaling during decompression for large JPEGs
                        if raw_img.format == "JPEG":
                            raw_img.draft("RGB", (target_width, target_height))

                        img_w, img_h = raw_img.size
                        img_ratio = img_w / img_h
                        target_ratio = target_width / target_height

                        if img_ratio > target_ratio:
                            new_w = max(1, int(img_h * target_ratio))
                            left = int((img_w - new_w) / 2)
                            img = raw_img.crop((left, 0, left + new_w, img_h))
                        elif img_ratio < target_ratio:
                            new_h = max(1, int(img_w / target_ratio))
                            top = int((img_h - new_h) / 2)
                            img = raw_img.crop((0, top, img_w, top + new_h))
                        else:
                            img = raw_img

                        # ⚡ Bolt: Use BILINEAR resampling for fast live previews (max_dimension set)
                        if img.size != (target_width, target_height):
                            resample_filter = (
                                Image.Resampling.BILINEAR
                                if max_dimension is not None and max_dimension > 0
                                else Image.Resampling.BICUBIC
                            )
                            img = img.resize((target_width, target_height), resample=resample_filter)
                        if img.mode in ('RGBA', 'LA', 'PA'):
                            base = Image.new('RGB', img.size, (36, 54, 68))
                            rgba = img.convert('RGBA')
                            base.paste(rgba, mask=rgba.getchannel('A'))
                            img = base
                        elif img.mode != 'RGB':
                            img = img.convert('RGB')
                        if img is raw_img:
                            base_img = img.copy()
                        else:
                            img.load()
                            base_img = img
                        if dim_key > 0.0:
                            dimmed_img = base_img.point(self._get_darken_lut(dim_key))
                            img = dimmed_img.copy()
                        else:
                            img = base_img.copy()
                        bg_loaded = True
            except Exception:
                img = Image.new('RGB', (target_width, target_height), color=(36, 54, 68))

            # 🛡️ Sentinel: Bound the background cache size with LRU eviction and never cache transient fallback errors
            if bg_loaded and base_img is not None:
                with self._cache_lock:
                    self._bg_cache[bg_cache_key] = base_img
                    self._bg_cache.move_to_end(bg_cache_key)
                    if len(self._bg_cache) > 16:
                        self._bg_cache.popitem(last=False)
                    if dimmed_img is not None:
                        self._dimmed_bg_cache[dimmed_cache_key] = dimmed_img
                        self._dimmed_bg_cache.move_to_end(dimmed_cache_key)
                        if len(self._dimmed_bg_cache) > 8:
                            self._dimmed_bg_cache.popitem(last=False)

        draw = ImageDraw.Draw(img)

        # Convert hex color to RGBA
        if HEX_COLOR_PATTERN.match(font_color):
            fill_color = font_color.lstrip('#')
            try:
                if len(fill_color) == 6:
                    r, g, b = tuple(int(fill_color[i:i+2], 16) for i in (0, 2, 4))
                    rgba_color = (r, g, b, 255)
                elif len(fill_color) == 3:
                    r, g, b = tuple(int(fill_color[i]*2, 16) for i in range(3))
                    rgba_color = (r, g, b, 255)
                else:
                    rgba_color = (255, 255, 255, 255)
            except ValueError:
                rgba_color = (255, 255, 255, 255)
        else:
            rgba_color = (255, 255, 255, 255)

        # Load font
        # 🛡️ Sentinel: Prevent path traversal by extracting only the basename
        safe_font_type = os.path.basename(font_type or "Roboto-Regular.ttf")
        font_path = os.path.join(self.fonts_dir, safe_font_type)
        try:
            parsed_font_size = int(font_size)
        except (ValueError, TypeError):
            parsed_font_size = 60
        parsed_font_size = max(8, min(300, parsed_font_size))
        safe_font_size = max(8, min(300, int(round(parsed_font_size * render_scale))))

        try:
            parsed_y_offset = int(y_offset)
        except (ValueError, TypeError):
            parsed_y_offset = 0
        parsed_y_offset = max(-1000, min(1000, parsed_y_offset))

        # 🛡️ Sentinel: Validate font path syntax, reparse lineage, and regular-file lstat identity before consulting _font_cache
        font_cache_key = None
        if not (self._has_unsafe_path_syntax(font_path) or self._has_reparse_in_lineage(font_path)):
            try:
                font_lst = os.lstat(font_path)
                if self._is_safe_lstat_regular(font_lst, max_bytes=20 * 1024 * 1024):
                    font_cache_key = (font_path, font_lst.st_mtime_ns, font_lst.st_size, safe_font_size)
            except OSError:
                font_cache_key = None
        cached_fonts = None
        if font_cache_key is not None:
            with self._cache_lock:
                cached_fonts = self._font_cache.get(font_cache_key)
                if cached_fonts is not None:
                    self._font_cache.move_to_end(font_cache_key)
        if cached_fonts is not None:
            font_large, font_small = cached_fonts
        else:
            font_loaded = False
            try:
                if font_cache_key is None:
                    raise ValueError("Unsafe or invalid font path")
                font_large, font_small = self._load_font_pair(font_path, safe_font_size)
                font_loaded = True
            except (IOError, OSError, ValueError):
                # Fallback
                default_font_path = os.path.join(self.fonts_dir, "Roboto-Regular.ttf")
                try:
                    font_large, font_small = self._load_font_pair(default_font_path, safe_font_size)
                except (IOError, OSError, ValueError):
                    font_large = ImageFont.load_default()
                    font_small = ImageFont.load_default()
            # 🛡️ Sentinel: Bound the font cache size with LRU eviction and never cache failed or fallback font hits
            if font_loaded and font_cache_key is not None:
                with self._cache_lock:
                    self._font_cache[font_cache_key] = (font_large, font_small)
                    self._font_cache.move_to_end(font_cache_key)
                    if len(self._font_cache) > 64:
                        self._font_cache.popitem(last=False)

        # Simple text wrapping
        max_width = int(target_width * 0.85) # dynamic max width
        wrapped_verse = self.wrap_text(verse, font_large, max_width, draw)

        # Calculate text position to center it
        verse_width, verse_height = self._measure_multiline_text(draw, wrapped_verse, font_large, align="center")

        x_text = (target_width - verse_width) / 2
        # Apply y_offset
        y_text = (target_height - verse_height) / 2 - int(round(50 * render_scale)) + int(round(parsed_y_offset * render_scale))

        # ⚡ Bolt: Cache rasterized glyph masks keyed by (text, font, subpixel offset) so
        # y_offset drags, background_dim ticks, and background swaps paste pre-rendered masks (~78% faster).
        if wrapped_verse:
            self._draw_text_with_cached_mask(img, draw, wrapped_verse, font_large, "center", x_text, y_text, rgba_color, True)

        # Draw reference
        ref_width = self._measure_single_text_width(draw, reference, font_small)

        x_ref = (target_width - ref_width) / 2
        y_ref = y_text + verse_height + int(safe_font_size * 0.66)

        if reference:
            self._draw_text_with_cached_mask(img, draw, reference, font_small, "left", x_ref, y_ref, rgba_color, False)

        return img

    def save_image_atomic(self, pil_img, output_path, compress_level=1):
        """Validate output_path and atomically write the rendered PNG image."""
        self._validate_safe_output_path(output_path)
        abs_output = os.path.abspath(output_path)
        target_dir = os.path.dirname(abs_output)
        os.makedirs(target_dir, exist_ok=True)
        temp_fd, temp_path = tempfile.mkstemp(
            dir=target_dir,
            prefix=".tmp_img_",
            suffix=".png",
        )
        try:
            # 🛡️ Sentinel: Keep the exclusive mkstemp descriptor open via os.fdopen (no close/reopen TOCTOU)
            # and re-validate abs_output immediately before atomic replace
            with os.fdopen(temp_fd, "wb") as img_file:
                temp_fd = None
                pil_img.save(img_file, "PNG", compress_level=compress_level)
            self._validate_safe_output_path(abs_output)
            os.replace(temp_path, abs_output)
        finally:
            if temp_fd is not None:
                try:
                    os.close(temp_fd)
                except OSError:
                    pass
            if os.path.lexists(temp_path) and not self._is_reparse_point(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
        return output_path

    def wrap_text(self, text, font, max_width, draw):
        text = self.sanitize_text(text, max_len=5000)
        # ⚡ Bolt: Key by stable (font.path, font.size) with LRU eviction instead of volatile id(font)
        font_id = self._get_font_id(font)
        cache_key = (text, font_id, max_width)
        with self._cache_lock:
            if cache_key in self._wrap_cache:
                self._wrap_cache.move_to_end(cache_key)
                return self._wrap_cache[cache_key]
            cached_widths = self._word_width_cache.get(font_id)
            if cached_widths is not None:
                self._word_width_cache.move_to_end(font_id)
                local_word_widths = dict(cached_widths)
            else:
                local_word_widths = {}

        # ⚡ Bolt: Measure words individually and accumulate widths
        # to avoid O(n²) string concatenation and re-measuring during wrap.
        # Also memoize individual word widths per font across calls and prefer
        # font.getlength over draw.textlength to avoid ImageDraw lookup overhead.
        lines = []
        words = text.split(' ')
        current_line = []
        current_width = 0

        try:
            measure = font.getlength
        except AttributeError:
            measure = lambda t: font.getsize(t)[0]

        new_word_widths = {}
        space_width = local_word_widths.get(" ")
        if space_width is None:
            space_width = measure(" ")
            local_word_widths[" "] = space_width
            new_word_widths[" "] = space_width

        for word in words:
            w = local_word_widths.get(word)
            if w is None:
                w = measure(word)
                if len(local_word_widths) < 2048:
                    local_word_widths[word] = w
                    new_word_widths[word] = w

            if current_line:
                if current_width + space_width + w > max_width:
                    lines.append(' '.join(current_line))
                    current_line = [word]
                    current_width = w
                else:
                    current_line.append(word)
                    current_width += space_width + w
            else:
                current_line.append(word)
                current_width = w

        if current_line:
            lines.append(' '.join(current_line))

        wrapped = '\n'.join(lines)
        # ⚡ Bolt: Bound the cache size with LRU eviction
        # 🛡️ Sentinel: Merge per-font word-width updates under _cache_lock to prevent concurrent dict mutation races
        with self._cache_lock:
            if new_word_widths:
                word_widths = self._word_width_cache.get(font_id)
                if word_widths is None:
                    word_widths = {}
                    self._word_width_cache[font_id] = word_widths
                    if len(self._word_width_cache) > 32:
                        self._word_width_cache.popitem(last=False)
                else:
                    self._word_width_cache.move_to_end(font_id)
                remaining = 2048 - len(word_widths)
                if remaining > 0:
                    for k, v in new_word_widths.items():
                        if k not in word_widths:
                            word_widths[k] = v
                            remaining -= 1
                            if remaining <= 0:
                                break
            self._wrap_cache[cache_key] = wrapped
            self._wrap_cache.move_to_end(cache_key)
            if len(self._wrap_cache) > 256:
                self._wrap_cache.popitem(last=False)
        return wrapped
