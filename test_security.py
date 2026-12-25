import os
import tempfile
import time
import unittest
from unittest.mock import patch
from PIL import Image

from generator import Generator
from getbible_api import GetBibleAPI


class TestSecurity(unittest.TestCase):
    def setUp(self):
        self.generator = Generator()

    def test_parse_reference_supports_circumflex_and_accents(self):
        book_nr, chapter, start_v, end_v = GetBibleAPI._parse_reference("Gênesis 1:1", lang="pt")
        self.assertEqual((book_nr, chapter, start_v, end_v), (1, "1", "1", None))

        book_nr, chapter, start_v, end_v = GetBibleAPI._parse_reference("Êxodo 20:1-3", lang="pt")
        self.assertEqual((book_nr, chapter, start_v, end_v), (2, "20", "1", "3"))

        book_nr, chapter, start_v, end_v = GetBibleAPI._parse_reference("1 Coríntios 13:4-7", lang="pt")
        self.assertEqual((book_nr, chapter, start_v, end_v), (46, "13", "4", "7"))

    def test_parse_reference_no_redos_and_bounds(self):
        # Oversized reference rejected early
        self.assertEqual(GetBibleAPI._parse_reference("João " + "a" * 120 + " 3:16", lang="pt"), (None, None, None, None))

        # Pathological whitespace string should finish virtually instantaneously (no catastrophic backtracking)
        evil = "1 " + " ".join(["word"] * 25) + "!"
        start = time.monotonic()
        res = GetBibleAPI._parse_reference(evil, lang="en")
        elapsed = time.monotonic() - start
        self.assertEqual(res, (None, None, None, None))
        self.assertLess(elapsed, 0.2)

    def test_get_passage_rejects_inverted_range(self):
        with patch.object(GetBibleAPI, "_fetch_chapter", return_value=("In the beginning", "And the earth", "And God said", "And God saw", "And God called")):
            self.assertIsNone(GetBibleAPI.get_passage("web", "Genesis 1:5-3", lang="en"))
            self.assertEqual(GetBibleAPI.get_passage("web", "Genesis 1:1-2", lang="en"), "In the beginning And the earth")

    def test_sanitize_filename_blocks_path_traversal(self):
        for payload in ["../../etc/passwd", r"..\Windows\System32\cmd.exe", "", "   ///   "]:
            cleaned = Generator.sanitize_filename(payload)
            self.assertNotIn("/", cleaned)
            self.assertNotIn("\\", cleaned)
            self.assertNotIn("..", cleaned)
            self.assertTrue(len(cleaned) > 0)

    def test_is_safe_regular_file_rejects_device_names_and_symlinks(self):
        self.assertFalse(Generator._is_safe_regular_file("CON"))
        self.assertFalse(Generator._is_safe_regular_file("NUL.png"))
        self.assertFalse(Generator._is_safe_regular_file("CON .png"))
        self.assertFalse(Generator._is_safe_regular_file("CON.tar.png"))
        self.assertFalse(Generator._is_safe_regular_file("verse.png:ads"))
        self.assertFalse(Generator._is_safe_regular_file(r"\\.\C:\file.png"))
        self.assertFalse(Generator._is_safe_regular_file(r"\\?\C:\file.png"))
        self.assertFalse(Generator._is_safe_regular_file("//./pipe/test.png"))

        with tempfile.TemporaryDirectory() as tmpdir:
            empty_file = os.path.join(tmpdir, "empty.png")
            with open(empty_file, "wb"):
                pass
            self.assertFalse(Generator._is_safe_regular_file(empty_file))

            valid_file = os.path.join(tmpdir, "valid.png")
            with open(valid_file, "wb") as f:
                f.write(b"1234")
            self.assertTrue(Generator._is_safe_regular_file(valid_file))

            link_path = os.path.join(tmpdir, "link.png")
            try:
                os.symlink(valid_file, link_path)
            except (OSError, NotImplementedError):
                # Symlink creation may require Developer Mode / elevation on Windows; mock _is_reparse_point
                with patch.object(Generator, "_is_reparse_point", side_effect=lambda p: p == os.path.abspath(valid_file)):
                    self.assertFalse(Generator._is_safe_regular_file(valid_file))
            else:
                self.assertFalse(Generator._is_safe_regular_file(link_path))

    def test_save_image_atomic_writes_png_and_rejects_unsafe_paths(self):
        img = Image.new("RGB", (32, 32), color=(10, 20, 30))
        with self.assertRaises(ValueError):
            self.generator.save_image_atomic(img, "CON.png")
        with self.assertRaises(ValueError):
            self.generator.save_image_atomic(img, r"\\.\pipe\test.png")

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "verse.png")
            self.generator.save_image_atomic(img, out_path)
            self.assertTrue(os.path.isfile(out_path))
            with open(out_path, "rb") as f:
                self.assertEqual(f.read(4), b"\x89PNG")

            with patch.object(Generator, "_is_reparse_point", side_effect=lambda p: p == os.path.abspath(out_path)):
                with self.assertRaises(ValueError):
                    self.generator.save_image_atomic(img, out_path)

    def test_save_image_atomic_uses_fdopen_and_revalidates_before_replace(self):
        img = Image.new("RGB", (32, 32), color=(10, 20, 30))
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "fdopen_verse.png")
            with patch("generator.os.fdopen", wraps=os.fdopen) as mock_fdopen:
                self.generator.save_image_atomic(img, out_path)
                self.assertTrue(mock_fdopen.called)
            with open(out_path, "rb") as f:
                self.assertEqual(f.read(4), b"\x89PNG")

            # Simulate symlink/junction swap on output_path during PNG encoding
            swapped_path = os.path.join(tmpdir, "swapped.png")
            with patch.object(Generator, "_has_reparse_in_lineage", side_effect=[False, True]):
                with self.assertRaises(ValueError):
                    self.generator.save_image_atomic(img, swapped_path)
            self.assertFalse(os.path.exists(swapped_path))
            self.assertEqual([n for n in os.listdir(tmpdir) if n.startswith(".tmp_img_")], [])

    def test_get_locale_string_blocks_format_attribute_traversal(self):
        rendered = self.generator.get_locale_string(
            "en",
            "alt_text_template",
            description="{verse.__class__}",
            verse="God is love",
            reference="1 John 4:8",
        )
        self.assertIn("{verse.__class__}", rendered)
        self.assertIn("God is love", rendered)

    def test_get_locale_string_single_pass_blocks_token_injection(self):
        rendered = self.generator.get_locale_string(
            "en",
            "alt_text_template",
            description="{verse}",
            verse="Literal {reference} token",
            reference="John 3:16",
        )
        self.assertIn("Literal {reference} token", rendered)
        self.assertEqual(rendered.count("John 3:16"), 1)

    def test_parse_reference_and_get_passage_reject_out_of_bounds_and_invalid_bible_id(self):
        self.assertEqual(GetBibleAPI._parse_reference("Psalms 151:1", lang="en"), (None, None, None, None))
        self.assertEqual(GetBibleAPI._parse_reference("Psalms 0:1", lang="en"), (None, None, None, None))
        self.assertEqual(GetBibleAPI._parse_reference("Psalms 119:201", lang="en"), (None, None, None, None))
        self.assertEqual(GetBibleAPI._parse_reference("Psalms 119:1-201", lang="en"), (None, None, None, None))

        with patch.object(GetBibleAPI, "_fetch_chapter") as mock_fetch:
            self.assertIsNone(GetBibleAPI.get_passage("../evil", "John 3:16", lang="en"))
            self.assertIsNone(GetBibleAPI.get_passage("", "John 3:16", lang="en"))
            mock_fetch.assert_not_called()

    def test_is_valid_raster_image_checks_magic_bytes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_png = os.path.join(tmpdir, "fake.png")
            with open(fake_png, "wb") as f:
                f.write(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
            self.assertFalse(Generator._is_valid_raster_image(fake_png))

            real_png = os.path.join(tmpdir, "real.png")
            Image.new("RGB", (8, 8), color=(0, 0, 0)).save(real_png, "PNG")
            self.assertTrue(Generator._is_valid_raster_image(real_png))

            real_jpg = os.path.join(tmpdir, "real.jpg")
            Image.new("RGB", (8, 8), color=(0, 0, 0)).save(real_jpg, "JPEG")
            self.assertTrue(Generator._is_valid_raster_image(real_jpg))

            # Verify _open_regular_nofollow rejects non-regular mode on open fd (TOCTOU protection)
            with patch("generator.os.fstat", return_value=os.stat_result((0o120777, 0, 0, 1, 0, 0, 10, 0, 0, 0))):
                self.assertFalse(Generator._is_valid_raster_image(real_png))

    def test_load_locales_rejects_unsafe_locale_files(self):
        with patch.object(Generator, "_open_regular_nofollow", side_effect=ValueError("Unsafe or invalid regular file")):
            gen = Generator()
            self.assertEqual(gen.locales, {})

    def test_generate_image_falls_back_when_fstat_exceeds_size_limit(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bg_path = os.path.join(tmpdir, "bg.png")
            Image.new("RGB", (16, 16), color=(200, 100, 50)).save(bg_path, "PNG")
            # Simulate a TOCTOU swap to > 20 MB on fstat after _is_safe_regular_file passed
            oversized_stat = os.stat_result((0o100644, 0, 0, 1, 0, 0, 21 * 1024 * 1024, 0, 0, 0))
            with patch("generator.os.fstat", return_value=oversized_stat):
                img = self.generator.generate_image(
                    "English",
                    "God is love",
                    "1 John 4:8",
                    custom_image_path=bg_path,
                    background_dim=0.0,
                    max_dimension=64,
                )
            self.assertEqual(img.size, (64, 64))
            # Solid fallback color (36, 54, 68) at pixel (0, 0) instead of (200, 100, 50)
            self.assertEqual(img.getpixel((0, 0)), (36, 54, 68))

    def test_generate_audio_uses_fdopen_and_revalidates_before_replace(self):
        class _FakeCommunicate:
            def __init__(self, *_args, **_kwargs):
                pass

            async def stream(self):
                yield {"type": "audio", "data": b"ID3mock"}

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "verse.mp3")
            with patch("generator.edge_tts.Communicate", _FakeCommunicate):
                with patch("generator.os.fdopen", wraps=os.fdopen) as mock_fdopen:
                    result = self.generator.generate_audio(
                        "English",
                        "God is love",
                        "1 John 4:8",
                        custom_output_path=out_path,
                    )
                    self.assertEqual(result, out_path)
                    self.assertTrue(mock_fdopen.called)
            with open(out_path, "rb") as f:
                self.assertEqual(f.read(), b"ID3mock")

            # Simulate symlink/junction swap on output_path during async TTS stream
            swapped_path = os.path.join(tmpdir, "swapped.mp3")
            with patch("generator.edge_tts.Communicate", _FakeCommunicate), patch.object(
                Generator, "_has_reparse_in_lineage", side_effect=[False, True]
            ):
                with self.assertRaises(ValueError):
                    self.generator.generate_audio(
                        "English",
                        "God is love",
                        "1 John 4:8",
                        custom_output_path=swapped_path,
                    )
            self.assertFalse(os.path.exists(swapped_path))
            self.assertEqual([n for n in os.listdir(tmpdir) if n.startswith(".tmp_tts_")], [])

    def test_open_regular_nofollow_blocks_reparse_and_inode_swap(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sample = os.path.join(tmpdir, "sample.txt")
            with open(sample, "wb") as f:
                f.write(b"ok")

            # Fallback reparse attribute detection works even when os.path.isjunction is absent (Python <3.12)
            fake_reparse = type("S", (), {"st_file_attributes": 0x400})()
            with patch("generator.os.path.islink", return_value=False), patch(
                "generator.os.path.isjunction", None, create=True
            ), patch("generator.stat.FILE_ATTRIBUTE_REPARSE_POINT", 0x400, create=True), patch(
                "generator.os.lstat", return_value=fake_reparse
            ):
                self.assertTrue(Generator._is_reparse_point(sample))

            # Verify inode mismatch between lstat and fstat is rejected (guards Windows where O_NOFOLLOW is 0)
            lst = os.stat_result((0o100644, 111, 222, 1, 0, 0, 2, 0, 0, 0))
            fst = os.stat_result((0o100644, 999, 222, 1, 0, 0, 2, 0, 0, 0))
            with patch.object(Generator, "_is_safe_regular_file", return_value=True), patch.object(
                Generator, "_is_reparse_point", return_value=False
            ), patch("generator.os.lstat", return_value=lst), patch("generator.os.fstat", return_value=fst):
                with self.assertRaises(ValueError):
                    Generator._open_regular_nofollow(sample, mode="rb")

    def test_has_unsafe_path_syntax_blocks_mixed_slash_device_namespaces(self):
        for payload in [
            r"/\.\C:\file.png",
            r"\/?\C:\file.png",
            "/??/C:/file.png",
            r"C:\temp\CON\verse.png",
            r"C:\temp\NUL.dir\verse.png",
            r"C:\temp\folder:ads\verse.png",
            "COM1/verse.png",
        ]:
            self.assertTrue(Generator._has_unsafe_path_syntax(payload), f"Expected rejection for {payload}")

    def test_fetch_chapter_rejects_redirects_and_strips_bidi_control_chars(self):
        class _FakeResponse:
            def __init__(self, status_code, payload):
                self.status_code = status_code
                self.headers = {}
                self._payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def iter_content(self, chunk_size=8192):
                yield self._payload

        GetBibleAPI._fetch_chapter.cache_clear()
        with patch.object(GetBibleAPI._session, "get", return_value=_FakeResponse(302, b"{}")):
            self.assertIsNone(GetBibleAPI.get_passage("web", "John 3:16", lang="en"))

        GetBibleAPI._fetch_chapter.cache_clear()
        payload = b'{"verses": [{"text": "For God\\u202E so\\u0007 loved\\u2066"}]}'
        with patch.object(GetBibleAPI._session, "get", return_value=_FakeResponse(200, payload)):
            self.assertEqual(GetBibleAPI.get_passage("web", "John 3:1", lang="en"), "For God so loved")

    def test_unc_paths_blocked_before_stat_or_lstat(self):
        unc_paths = [
            r"\\attacker.example\share\bg.png",
            "//attacker.example/share/bg.png",
            r"\/attacker.example\share\bg.png",
        ]
        with patch("generator.os.stat", side_effect=AssertionError("os.stat should not be called on UNC paths")), patch(
            "generator.os.lstat", side_effect=AssertionError("os.lstat should not be called on UNC paths")
        ), patch("generator.os.path.lexists", side_effect=AssertionError("lexists should not be called on UNC paths")):
            for unc in unc_paths:
                self.assertTrue(Generator._has_unsafe_path_syntax(unc))
                self.assertFalse(Generator._is_safe_regular_file(unc))
                self.assertEqual(self.generator._resolve_valid_image(unc), (False, 0))
                with self.assertRaises(ValueError):
                    self.generator._validate_safe_output_path(unc)

    def test_generator_strips_control_and_bidi_chars_from_user_inputs(self):
        poisoned_verse = "For God\x00\x07\u202e so\u2066 loved\nthe world"
        poisoned_ref = "John\u202e 3:16\x1b"
        alt_text, caption = self.generator.generate_texts("English", poisoned_verse, poisoned_ref)
        for output in (alt_text, caption):
            self.assertNotIn("\x00", output)
            self.assertNotIn("\x07", output)
            self.assertNotIn("\x1b", output)
            self.assertNotIn("\u202e", output)
            self.assertNotIn("\u2066", output)
            self.assertIn("For God so loved\nthe world", output)
            self.assertIn("John 3:16", output)

        captured = []

        class _FakeCommunicate:
            def __init__(self, text, *_args, **_kwargs):
                captured.append(text)

            async def stream(self):
                yield {"type": "audio", "data": b"ID3mock"}

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = os.path.join(tmpdir, "clean.mp3")
            with patch("generator.edge_tts.Communicate", _FakeCommunicate):
                self.generator.generate_audio(
                    "English",
                    poisoned_verse,
                    poisoned_ref,
                    custom_output_path=out_path,
                )
        self.assertEqual(len(captured), 1)
        self.assertNotIn("\x00", captured[0])
        self.assertNotIn("\u202e", captured[0])
        self.assertIn("John, chapter 3, verse 16.", captured[0])

    def test_is_valid_raster_image_rejects_corrupted_headers_and_extreme_dimensions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            truncated_png = os.path.join(tmpdir, "truncated.png")
            with open(truncated_png, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\nnot_an_ihdr_chunk")
            self.assertFalse(Generator._is_valid_raster_image(truncated_png))

            valid_png = os.path.join(tmpdir, "valid.png")
            Image.new("RGB", (16, 16), color=(1, 2, 3)).save(valid_png, "PNG")
            self.assertTrue(Generator._is_valid_raster_image(valid_png))
            with patch("generator.MAX_IMAGE_DIMENSION", 8):
                self.assertFalse(Generator._is_valid_raster_image(valid_png))

        with patch("generator.os.path.lexists", side_effect=AssertionError("lexists should not run on UNC paths")):
            self.assertTrue(Generator._has_reparse_in_lineage(r"\\attacker.example\share\out"))

    def test_generate_image_rejects_extreme_aspect_ratio_exceeding_max_dimension(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            wide_png = os.path.join(tmpdir, "wide.png")
            Image.new("RGB", (32, 4), color=(200, 100, 50)).save(wide_png, "PNG")
            # Total pixels (128) <= MAX_IMAGE_PIXELS (1000), but width (32) > MAX_IMAGE_DIMENSION (16)
            with patch("generator.MAX_IMAGE_PIXELS", 1000), patch("generator.MAX_IMAGE_DIMENSION", 16):
                self.assertFalse(Generator._is_valid_raster_image(wide_png))
                with patch.object(self.generator, "_resolve_valid_image", return_value=(True, 0)):
                    img = self.generator.generate_image(
                        "English",
                        "God is love",
                        "1 John 4:8",
                        custom_image_path=wide_png,
                        background_dim=0.0,
                        max_dimension=64,
                    )
            self.assertEqual(img.getpixel((0, 0)), (36, 54, 68))

    def test_load_font_pair_enforces_nofollow_and_sfnt_magic_bytes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bogus_font = os.path.join(tmpdir, "bogus.ttf")
            with open(bogus_font, "wb") as f:
                f.write(b"NOT_A_VALID_SFNT_FONT_HEADER_PAYLOAD")
            with self.assertRaises(OSError):
                Generator._load_font_pair(bogus_font, 24)

            roboto = os.path.join(self.generator.fonts_dir, "Roboto-Regular.ttf")
            if os.path.isfile(roboto):
                large, _small = Generator._load_font_pair(roboto, 24)
                self.assertEqual(Generator._get_font_id(large), (roboto, 24))

                # Ancestor symlink/junction in font path lineage must still be blocked even on cache hit
                with patch.object(Generator, "_has_reparse_in_lineage", return_value=True):
                    with self.assertRaises(ValueError):
                        Generator._load_font_pair(roboto, 24)

    def test_has_unsafe_path_syntax_blocks_extended_windows_device_names(self):
        for payload in ["CONIN$", "CONOUT$.png", r"C:\temp\CLOCK$\verse.png", "conin$.mp3"]:
            self.assertTrue(Generator._has_unsafe_path_syntax(payload), f"Expected rejection for {payload}")

    def test_open_regular_nofollow_rejects_nonregular_before_open_and_guards_locales(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            sample = os.path.join(tmpdir, "fifo.txt")
            with open(sample, "wb") as f:
                f.write(b"ok")

            fifo_stat = os.stat_result((0o010644, 111, 222, 1, 0, 0, 2, 0, 0, 0))
            with patch.object(Generator, "_is_safe_regular_file", return_value=True), patch.object(
                Generator, "_is_reparse_point", return_value=False
            ), patch("generator.os.lstat", return_value=fifo_stat), patch(
                "generator.os.open", side_effect=AssertionError("os.open should not run on non-regular files")
            ):
                with self.assertRaises(ValueError):
                    Generator._open_regular_nofollow(sample, mode="rb")

        locales_dir = os.path.join(self.generator.base_dir, "locales")
        self.generator.locales.clear()
        with patch.object(
            Generator, "_has_reparse_in_lineage", side_effect=lambda p: p == locales_dir
        ), patch("generator.os.path.isdir", side_effect=AssertionError("os.path.isdir should not run on reparse locales_dir")):
            self.generator.load_locales()
            self.assertEqual(self.generator.locales, {})

    def test_is_safe_regular_file_and_resolve_valid_image_reject_lstat_reparse_point(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            valid_png = os.path.join(tmpdir, "valid.png")
            Image.new("RGB", (8, 8), color=(1, 2, 3)).save(valid_png, "PNG")
            # Warm cache with valid file first
            self.assertEqual(self.generator._resolve_valid_image(valid_png)[0], True)

            reparse_stat = type(
                "S",
                (),
                {
                    "st_mode": 0o100644,
                    "st_size": os.path.getsize(valid_png),
                    "st_mtime_ns": os.lstat(valid_png).st_mtime_ns,
                    "st_file_attributes": 0x400,
                },
            )()
            with patch.object(Generator, "_has_reparse_in_lineage", return_value=False), patch(
                "generator.stat.FILE_ATTRIBUTE_REPARSE_POINT", 0x400, create=True
            ), patch("generator.os.lstat", return_value=reparse_stat):
                self.assertFalse(Generator._is_safe_regular_file(valid_png))
                self.assertEqual(self.generator._resolve_valid_image(valid_png), (False, 0))

    def test_get_text_mask_bounds_large_allocations_and_falls_back(self):
        from PIL import ImageDraw, ImageFont

        canvas = Image.new("RGB", (64, 64), color=(0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        font = ImageFont.load_default()
        with patch.object(self.generator, "_get_text_bbox", return_value=(0, 0, 5000, 5000)):
            mask_entry = self.generator._get_text_mask(draw, "oversized", font, "center", 0.0, 0.0, True)
        self.assertIsNone(mask_entry)
        self.assertEqual(len(self.generator._text_mask_cache), 0)

        # Fallback rendering via generate_image must still succeed without OOM
        oversized_verse = ("W" * 100 + "\n") * 49
        img = self.generator.generate_image("English", oversized_verse, "John 3:16", font_size=120)
        self.assertEqual(img.size, (1080, 1080))
        self.assertEqual(len(self.generator._text_mask_cache), 1)

    def test_background_luminance_cache_revalidates_reparse_and_file_changes(self):
        from collections import OrderedDict
        import main

        app = main.App.__new__(main.App)
        app.generator = self.generator
        app.bg_var = None
        app._bg_luminance_cache = OrderedDict()

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "bg.png")
            Image.new("RGB", (32, 32), color=(0, 0, 0)).save(img_path, "PNG")
            app.custom_image_path = img_path

            dark_lum = app._get_background_luminance()
            self.assertLess(dark_lum, 0.05)

            # Replacing image with a bright one (different size/mtime) must invalidate cache
            Image.new("RGB", (48, 48), color=(255, 255, 255)).save(img_path, "PNG")
            bright_lum = app._get_background_luminance()
            self.assertGreater(bright_lum, 0.9)

            # Reparse-point swap on cached path must return fallback without reading cached entry
            with patch.object(Generator, "_has_reparse_in_lineage", return_value=True):
                self.assertEqual(app._get_background_luminance(), 0.25)

            # Invalid/non-raster file must not pollute luminance cache
            bad_path = os.path.join(tmpdir, "bad.png")
            with open(bad_path, "wb") as f:
                f.write(b"NOT_AN_IMAGE")
            app.custom_image_path = bad_path
            self.assertEqual(app._get_background_luminance(), 0.25)
            bad_st = os.lstat(bad_path)
            self.assertNotIn((bad_path, bad_st.st_mtime_ns, bad_st.st_size), app._bg_luminance_cache)

    def test_has_reparse_in_lineage_blocks_unc_cwd_and_open_output_uses_explore(self):
        import main

        with patch("generator.os.path.abspath", return_value=r"\\attacker-server\share\assets\default.png"), patch(
            "generator.os.lstat", side_effect=AssertionError("os.lstat must not be called on UNC path")
        ):
            self.assertTrue(Generator._has_reparse_in_lineage("assets/default.png"))

        app = main.App.__new__(main.App)
        app.generator = self.generator
        app.get_lang_key = lambda: "en"
        app._set_status = lambda *args, **kwargs: None
        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, "verse.png")
            app.last_generated_image_path = img_path
            with patch.object(main.os, "startfile", create=True) as mock_startfile:
                app.open_output_folder()
                mock_startfile.assert_called_once_with(os.path.abspath(tmpdir), "explore")

    def test_concurrent_lut_and_wrap_text_caches_are_thread_safe_and_bounded(self):
        from concurrent.futures import ThreadPoolExecutor
        from PIL import ImageDraw, ImageFont

        canvas = Image.new("RGB", (64, 64), color=(0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        font = ImageFont.load_default()

        def worker(idx):
            lut = Generator._get_darken_lut(round(0.01 * ((idx % 45) + 1), 2))
            assert len(lut) == 256 * 3
            words = " ".join(f"w{idx}_{j}" for j in range(20))
            wrapped = self.generator.wrap_text(words, font, 80, draw)
            assert wrapped

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(worker, range(120)))

        self.assertLessEqual(len(Generator.DARKEN_LUTS), 33)
        for widths in self.generator._word_width_cache.values():
            self.assertLessEqual(len(widths), 2048)

    def test_getbible_session_blocks_cookies_and_validates_origin_and_content_length(self):
        class _FakeResponse:
            def __init__(self, status_code=200, url="https://api.getbible.net/v2/web/43/3.json", headers=None, payload=b"{}"):
                self.status_code = status_code
                self.url = url
                self.headers = headers or {}
                self._payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def raise_for_status(self):
                pass

            def iter_content(self, chunk_size=8192):
                yield self._payload

        self.assertEqual(GetBibleAPI._session.cookies.get_policy().allowed_domains(), ())
        GetBibleAPI._fetch_chapter.cache_clear()
        with patch.object(
            GetBibleAPI._session,
            "get",
            return_value=_FakeResponse(url="https://evil.example/payload.json"),
        ):
            self.assertIsNone(GetBibleAPI.get_passage("web", "John 3:16", lang="en"))

        GetBibleAPI._fetch_chapter.cache_clear()
        with patch.object(
            GetBibleAPI._session,
            "get",
            return_value=_FakeResponse(headers={"Content-Length": f" {GetBibleAPI.MAX_RESPONSE_BYTES + 1} "}),
        ):
            self.assertIsNone(GetBibleAPI.get_passage("web", "John 3:16", lang="en"))

    def test_unsafe_path_syntax_blocks_control_chars_trailing_space_dot_and_reparse_output_dir(self):
        for payload in [
            "verse.png ",
            "verse.png.",
            r"C:\temp\dir \verse.png",
            r"C:\temp\dir.\verse.png",
            "verse\n.png",
            "verse\x1b.png",
            "verse\x7f.png",
        ]:
            self.assertTrue(Generator._has_unsafe_path_syntax(payload), f"Expected rejection for {payload!r}")

        with patch.object(Generator, "_has_reparse_in_lineage", return_value=True), patch(
            "generator.os.makedirs", side_effect=AssertionError("os.makedirs should not run on reparse output_dir")
        ):
            Generator()

    def test_drive_relative_paths_and_cached_font_reparse_blocked(self):
        for payload in ["C:verse.png", "C:", "d:out\\card.png"]:
            self.assertTrue(Generator._has_unsafe_path_syntax(payload), f"Expected rejection for {payload!r}")
            self.assertFalse(Generator._is_safe_regular_file(payload))
            with self.assertRaises(ValueError):
                Generator._validate_safe_output_path(payload)

        # Warm _font_cache, then simulate reparse swap on fonts_dir/font_path
        self.generator.generate_image("English", "God is love", "1 John 4:8", font_type="Roboto-Bold.ttf", max_dimension=64)
        bold_font = os.path.join(self.generator.fonts_dir, "Roboto-Bold.ttf")
        with patch.object(Generator, "_has_reparse_in_lineage", side_effect=lambda p: p == bold_font), patch.object(
            Generator, "_load_font_pair", wraps=Generator._load_font_pair
        ) as mock_load:
            img = self.generator.generate_image("English", "God is love", "1 John 4:8", font_type="Roboto-Bold.ttf", max_dimension=64)
            self.assertEqual(img.size, (64, 64))
            self.assertEqual(mock_load.call_count, 1)
            self.assertEqual(os.path.basename(mock_load.call_args[0][0]), "Roboto-Regular.ttf")

    def test_font_cache_keys_lstat_identity_and_never_caches_fallbacks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            gen = Generator()
            gen.fonts_dir = tmpdir
            custom_font = os.path.join(tmpdir, "Custom.ttf")
            with open(custom_font, "wb") as f:
                f.write(b"NOT_A_VALID_SFNT_FONT")

            gen.generate_image("English", "God is love", "1 John 4:8", font_type="Custom.ttf", max_dimension=64)
            self.assertEqual(len(gen._font_cache), 0)

            real_font = os.path.join(self.generator.fonts_dir, "Roboto-Regular.ttf")
            with open(real_font, "rb") as src, open(custom_font, "wb") as dst:
                dst.write(src.read())
            gen.generate_image("English", "God is love", "1 John 4:8", font_type="Custom.ttf", max_dimension=64)
            self.assertEqual(len(gen._font_cache), 1)

            # Replacing font file with invalid content (different mtime/size) must bypass old cache entry
            with open(custom_font, "wb") as f:
                f.write(b"CORRUPTED_FONT")
            with patch.object(gen, "_load_font_pair", wraps=gen._load_font_pair) as mock_load:
                gen.generate_image("English", "God is love", "1 John 4:8", font_type="Custom.ttf", max_dimension=64)
                self.assertGreaterEqual(mock_load.call_count, 1)

    def test_generate_audio_pins_abs_output_and_blocks_drive_relative(self):
        with self.assertRaises(ValueError):
            self.generator.generate_audio("English", "God is love", "1 John 4:8", custom_output_path="C:verse.mp3")

        with tempfile.TemporaryDirectory() as tmpdir1, tempfile.TemporaryDirectory() as tmpdir2:
            orig_cwd = os.getcwd()
            os.chdir(tmpdir1)
            try:
                class _CwdMutatingCommunicate:
                    def __init__(self, *_args, **_kwargs):
                        pass

                    async def stream(self):
                        os.chdir(tmpdir2)
                        yield {"type": "audio", "data": b"ID3mock"}

                with patch("generator.edge_tts.Communicate", _CwdMutatingCommunicate):
                    out = self.generator.generate_audio("English", "God is love", "1 John 4:8", custom_output_path="verse.mp3")
                self.assertEqual(out, "verse.mp3")
                self.assertTrue(os.path.isfile(os.path.join(tmpdir1, "verse.mp3")))
                self.assertFalse(os.path.exists(os.path.join(tmpdir2, "verse.mp3")))
            finally:
                os.chdir(orig_cwd)


if __name__ == "__main__":
    unittest.main()
