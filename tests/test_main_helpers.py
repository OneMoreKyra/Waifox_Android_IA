"""Tests unitarios de los helpers puros de main.py (sin red ni Android).

main.py importa yt_dlp al cargar y aplica el puente FFmpeg de Chaquopy;
fuera de Android yt_dlp puede no estar instalado, asi que se instala un
stub minimo en sys.modules antes de importar. Los imports de Chaquopy/Java
ya van dentro de try/except en main.py y no necesitan stub.

Ejecutar desde la raiz del repo:
    python3 -m unittest discover -s tests -v
    # o, si esta instalado: python3 -m pytest tests/
"""

import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

MAIN_PY = Path(__file__).resolve().parents[1] / "app" / "src" / "main" / "python" / "main.py"


def _stub_yt_dlp():
    """Stub minimo con lo que apply_ffmpeg_bridge() toca al importar."""
    yt_dlp = types.ModuleType("yt_dlp")
    utils = types.ModuleType("yt_dlp.utils")
    postprocessor = types.ModuleType("yt_dlp.postprocessor")
    pp_ffmpeg = types.ModuleType("yt_dlp.postprocessor.ffmpeg")
    pp_common = types.ModuleType("yt_dlp.postprocessor.common")
    version = types.ModuleType("yt_dlp.version")

    class _Popen:
        @classmethod
        def run(cls, cmd, *args, **kwargs):
            raise NotImplementedError

    class _FFmpegPostProcessor:
        pass

    class _YoutubeDL:
        def __init__(self, params=None):
            self.params = params or {}

    utils.Popen = _Popen
    utils._configuration_args = lambda *a, **k: []
    pp_ffmpeg.FFmpegPostProcessor = _FFmpegPostProcessor
    version.__version__ = "0.0.0-stub"
    yt_dlp.utils = utils
    yt_dlp.postprocessor = postprocessor
    yt_dlp.version = version
    yt_dlp.YoutubeDL = _YoutubeDL
    postprocessor.ffmpeg = pp_ffmpeg
    postprocessor.common = pp_common
    sys.modules.update({
        "yt_dlp": yt_dlp,
        "yt_dlp.utils": utils,
        "yt_dlp.postprocessor": postprocessor,
        "yt_dlp.postprocessor.ffmpeg": pp_ffmpeg,
        "yt_dlp.postprocessor.common": pp_common,
        "yt_dlp.version": version,
    })


def _load_main():
    try:
        import yt_dlp  # noqa: F401
    except ImportError:
        _stub_yt_dlp()
    spec = importlib.util.spec_from_file_location("waifox_main", MAIN_PY)
    module = importlib.util.module_from_spec(spec)
    sys.modules["waifox_main"] = module
    spec.loader.exec_module(module)
    return module


main = _load_main()
friendly_error = main.friendly_error
normalize_video_url = main.normalize_video_url
sanitize_filename = main.sanitize_filename


class TestSanitizeFilename(unittest.TestCase):
    def test_plain_name_unchanged(self):
        self.assertEqual(sanitize_filename("Mi video favorito"), "Mi video favorito")

    def test_removes_filesystem_unsafe_chars(self):
        self.assertEqual(
            sanitize_filename('a<b>c:d"e/f\\g|h?i*j'), "abcdefghij")

    def test_strips_surrounding_whitespace(self):
        self.assertEqual(sanitize_filename("  hola  "), "hola")

    def test_empty_falls_back_to_video(self):
        self.assertEqual(sanitize_filename(""), "video")
        self.assertEqual(sanitize_filename("   "), "video")

    def test_only_unsafe_chars_falls_back_to_video(self):
        self.assertEqual(sanitize_filename('<>:"/\\|?*'), "video")

    def test_non_string_is_stringified(self):
        self.assertEqual(sanitize_filename(123), "123")

    def test_unicode_and_dots_preserved(self):
        self.assertEqual(sanitize_filename("Canción 🎵 en vivo.mp4"),
                         "Canción 🎵 en vivo.mp4")

    def test_long_name_truncated_to_150_with_ellipsis(self):
        result = sanitize_filename("x" * 300)
        self.assertEqual(len(result), 150)
        self.assertTrue(result.endswith("..."))

    def test_name_at_limit_not_truncated(self):
        self.assertEqual(sanitize_filename("x" * 150), "x" * 150)


class TestFriendlyError(unittest.TestCase):
    def assertFriendly(self, raw, expected_fragment):
        result = friendly_error(raw)
        self.assertIn(expected_fragment, result)
        return result

    def test_empty_and_none_are_unknown(self):
        self.assertEqual(friendly_error(""), main.UNKNOWN_ERROR_MSG)
        self.assertEqual(friendly_error(None), main.UNKNOWN_ERROR_MSG)

    def test_unrecognized_error_is_unknown(self):
        self.assertEqual(friendly_error("xyzzy plugh"), main.UNKNOWN_ERROR_MSG)

    def test_own_messages_preserved(self):
        self.assertFriendly("URL vacía", "Pega primero el enlace")
        self.assertFriendly("url vacia", "Pega primero el enlace")
        self.assertFriendly("sin audio disponible", "no tiene pista de audio")
        self.assertFriendly("formato de video inválido", "no contiene video")
        self.assertFriendly("no se pudo generar el archivo", "no se completó")

    def test_no_ffmpeg_is_unknown(self):
        self.assertEqual(friendly_error("no ffmpeg found"), main.UNKNOWN_ERROR_MSG)

    def test_bot_block(self):
        self.assertFriendly("Sign in to confirm you're not a bot", "anti-bot")

    def test_private_or_login(self):
        self.assertFriendly("Private video. Sign in if you've been granted access",
                            "requiere iniciar sesión o es privado")

    def test_age_restricted(self):
        self.assertFriendly("This video is age-restricted", "restricción de edad")

    def test_geo_blocked(self):
        self.assertFriendly("This video is not available in your country",
                            "no está disponible en tu país")

    def test_copyright_removed(self):
        self.assertFriendly("removed by the uploader due to copyright",
                            "derechos de autor")

    def test_unavailable(self):
        self.assertFriendly("Video unavailable", "ya no está disponible")
        self.assertFriendly("HTTP Error 404: Not Found", "ya no está disponible")

    def test_unsupported_url(self):
        self.assertFriendly("ERROR: Unsupported URL: https://example.com/x",
                            "enlace no es compatible")

    def test_format_not_available(self):
        self.assertFriendly("Requested format is not available",
                            "calidad elegida ya no está disponible")

    def test_rate_limited(self):
        self.assertFriendly("HTTP Error 429: Too Many Requests",
                            "limitando las descargas")

    def test_forbidden(self):
        self.assertFriendly("HTTP Error 403: Forbidden", "acceso denegado")

    def test_server_error(self):
        self.assertFriendly("HTTP Error 503: Service Unavailable",
                            "problemas en sus servidores")

    def test_connection_problem(self):
        self.assertFriendly("urlopen error timed out", "problema de conexión")

    def test_processing_failure(self):
        self.assertFriendly("ffmpeg exited with code 1 during merging",
                            "falló al procesarlo")

    def test_no_space(self):
        self.assertFriendly("OSError: [Errno 28] No space left on device",
                            "espacio libre")

    def test_live_event(self):
        self.assertFriendly("This live event will begin in 2 hours",
                            "transmisión en vivo")

    def test_raw_error_not_leaked(self):
        raw = "HTTP Error 403 for https://secret.example/video?id=123"
        self.assertNotIn("secret.example", friendly_error(raw))


class _FakeResponse:
    def __init__(self, final_url):
        self._final_url = final_url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def geturl(self):
        return self._final_url


class TestNormalizeVideoUrl(unittest.TestCase):
    def test_empty_and_none(self):
        self.assertEqual(normalize_video_url(""), "")
        self.assertEqual(normalize_video_url(None), "")

    def test_strips_whitespace(self):
        self.assertEqual(normalize_video_url("  https://youtu.be/abc  "),
                         "https://youtu.be/abc")

    def test_non_facebook_unchanged(self):
        url = "https://www.youtube.com/watch?v=abc123"
        self.assertEqual(normalize_video_url(url), url)

    def test_fb_watch_unchanged(self):
        url = "https://fb.watch/abc123/"
        self.assertEqual(normalize_video_url(url), url)

    def test_mobile_facebook_hosts_become_www(self):
        for host in ("m", "mbasic", "touch"):
            self.assertEqual(
                normalize_video_url(f"https://{host}.facebook.com/watch/?v=123"),
                "https://www.facebook.com/watch/?v=123")

    def test_mobile_host_case_insensitive(self):
        self.assertEqual(
            normalize_video_url("HTTPS://M.FACEBOOK.COM/watch/?v=123"),
            "https://www.facebook.com/watch/?v=123")

    def test_www_facebook_unchanged(self):
        url = "https://www.facebook.com/watch/?v=123"
        self.assertEqual(normalize_video_url(url), url)

    def _with_urlopen(self, fake):
        return mock.patch.object(main.urllib.request, "urlopen", fake)

    def test_share_reel_resolves_to_canonical(self):
        share = "https://www.facebook.com/share/r/AbC123/"
        canonical = "https://www.facebook.com/reel/987654321"
        with self._with_urlopen(lambda req, timeout=None: _FakeResponse(canonical)):
            self.assertEqual(normalize_video_url(share), canonical)

    def test_share_video_resolves_to_canonical(self):
        share = "https://www.facebook.com/share/v/XyZ789/"
        canonical = "https://www.facebook.com/watch/?v=123456"
        with self._with_urlopen(lambda req, timeout=None: _FakeResponse(canonical)):
            self.assertEqual(normalize_video_url(share), canonical)

    def test_share_resolution_failure_keeps_original(self):
        # share/r/ nunca se reescribe a share/v/ ni al reves: si no se puede
        # resolver, el enlace original queda tal cual.
        share = "https://www.facebook.com/share/r/AbC123/"

        def boom(req, timeout=None):
            raise OSError("sin red")

        with self._with_urlopen(boom):
            self.assertEqual(normalize_video_url(share), share)

    def test_share_redirect_to_login_keeps_original(self):
        share = "https://www.facebook.com/share/v/XyZ789/"
        login = "https://www.facebook.com/login/?next=%2Fwatch"
        with self._with_urlopen(lambda req, timeout=None: _FakeResponse(login)):
            self.assertEqual(normalize_video_url(share), share)

    def test_share_redirect_off_facebook_keeps_original(self):
        share = "https://www.facebook.com/share/r/AbC123/"
        elsewhere = "https://example.com/reel/987654321"
        with self._with_urlopen(lambda req, timeout=None: _FakeResponse(elsewhere)):
            self.assertEqual(normalize_video_url(share), share)


if __name__ == "__main__":
    unittest.main()
