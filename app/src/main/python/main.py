import sys
import os
from pathlib import Path
import json
import uuid
import time
import logging
from datetime import datetime, timezone
import urllib.request
import threading
import subprocess
import shutil
import tempfile
import math
import traceback
import re
import zipfile
import importlib

# Carga previa de yt-dlp actualizado si existe en el almacenamiento interno de la app
def _setup_custom_ytdlp_path():
    try:
        from com.chaquo.python import Python
        context = Python.getPlatform().getApplication()
        if context:
            files_dir = context.getFilesDir().getAbsolutePath()
            custom_path = os.path.join(files_dir, "ytdlp_update")
            if os.path.isdir(custom_path) and custom_path not in sys.path:
                sys.path.insert(0, custom_path)
    except Exception:
        pass

_setup_custom_ytdlp_path()
import yt_dlp

REPO_OWNER = "OneMoreKyra"
REPO_NAME = "Waifox_Android_IA"
UPDATE_CHANNEL = "Android"
CURRENT_VERSION = "2.2.2"
# Endpoint del Worker intermediario (ver worker/). Sin secretos en la app:
# el webhook de Discord vive solo como secreto del Worker.
REPORT_ENDPOINT = "https://waifox-reports.sunna-140.workers.dev/report"
PING_ENDPOINT = "https://waifox-reports.sunna-140.workers.dev/ping"

logger = logging.getLogger(__name__)

def log_android(msg):
    try:
        from android.util import Log

        Log.d("Python-YT", str(msg))
    except Exception:
        print(f"Python-YT: {msg}")

# --- FFmpeg Android Bridge ---
def apply_ffmpeg_bridge():
    try:
        import yt_dlp.postprocessor.ffmpeg
        import yt_dlp.utils
        import yt_dlp.postprocessor.common

        orig_popen_run = yt_dlp.utils.Popen.run

        def _clean_opts(opts):
            cleaned = []
            for opt in opts:
                s = str(opt)
                if s.startswith("file:/") and not s.startswith("file://"):
                    cleaned.append(s[5:])
                elif s.startswith("file://"):
                    cleaned.append(s[7:])
                else:
                    cleaned.append(s)
            return cleaned

        def _clean_probe_json(text):
            if not text:
                return text
            try:
                json.loads(text)
                return text
            except Exception:
                pass

            first_brace = text.find('{')
            last_brace = text.rfind('}')
            if first_brace != -1 and last_brace != -1 and last_brace > first_brace:
                candidate = text[first_brace:last_brace+1]
                valid_lines = []
                for line in candidate.splitlines():
                    s = line.strip()
                    if not s:
                        continue
                    if s in ('{', '}', '[', ']', '},', '],', ','):
                        valid_lines.append(s)
                    elif re.match(r'^"[^"]+"\s*:\s*', s):
                        valid_lines.append(s)
                    elif re.match(r'^(true|false|null|\d+|"[^"]*")\s*,?$', s):
                        valid_lines.append(s)
                    elif s.endswith(',') and (s[:-1] in ('{', '}', '[', ']') or re.match(r'^"[^"]+"\s*:\s*', s[:-1])):
                        valid_lines.append(s)

                filtered = '\n'.join(valid_lines)
                filtered = re.sub(r'{\s*,+', '{', filtered)
                filtered = re.sub(r'\[\s*,+', '[', filtered)
                filtered = re.sub(r',+\s*,+', ',', filtered)
                filtered = re.sub(r',+\s*}', '}', filtered)
                filtered = re.sub(r',+\s*]', ']', filtered)

                try:
                    json.loads(filtered)
                    return filtered
                except Exception:
                    pass
            return text

        @classmethod
        def patched_popen_run(cls, cmd, *args, **kwargs):
            if isinstance(cmd, list) and len(cmd) > 0 and (cmd[0] == "/system/bin/true" or "ffmpeg" in str(cmd[0]) or "ffprobe" in str(cmd[0])):
                cmd_str = ' '.join(str(c) for c in cmd)
                log_android(f"FFmpeg Bridge (Popen interceptado): {cmd_str}")
                try:
                    from com.arthenica.ffmpegkit import ReturnCode
                    real_opts = _clean_opts(cmd[1:])

                    is_probe = any(arg in cmd for arg in ["-show_format", "-show_streams", "-show_entries", "-print_format", "ffprobe"]) or ("ffprobe" in str(cmd[0]))

                    if is_probe:
                        from com.arthenica.ffmpegkit import FFprobeKit
                        # Silenciamos banners informativos en ffprobe para evitar que se mezclen con el JSON
                        probe_opts = []
                        skip_next = False
                        for i, opt in enumerate(real_opts):
                            if skip_next:
                                skip_next = False
                                continue
                            if opt in ("-v", "-loglevel"):
                                skip_next = True
                                continue
                            probe_opts.append(opt)
                        probe_opts = ["-v", "error"] + probe_opts

                        session = FFprobeKit.executeWithArguments(probe_opts)
                        rc = session.getReturnCode()
                        out = ""
                        try:
                            if hasattr(session, "getOutput") and session.getOutput():
                                out = str(session.getOutput())
                        except Exception:
                            pass
                        logs = session.getAllLogsAsString() or ""
                        if not out:
                            out = logs

                        cleaned_json = _clean_probe_json(out)
                        if ReturnCode.isSuccess(rc):
                            log_android(f"FFprobe Bridge: Éxito ({len(cleaned_json)} chars).")
                            return cleaned_json, logs, 0
                        else:
                            # Si aun con error logramos extraer un JSON valido, devolverlo
                            try:
                                json.loads(cleaned_json)
                                return cleaned_json, logs, 0
                            except Exception:
                                pass
                            log_android(f"FFprobe Bridge ERROR: {logs}")
                            return cleaned_json, logs, (rc.getValue() if hasattr(rc, 'getValue') else 1)
                    else:
                        from com.arthenica.ffmpegkit import FFmpegKit
                        session = FFmpegKit.executeWithArguments(real_opts)
                        rc = session.getReturnCode()
                        logs = session.getAllLogsAsString() or ""
                        if ReturnCode.isSuccess(rc):
                            log_android("FFmpeg Bridge (Popen): Éxito.")
                            return logs, logs, 0
                        else:
                            log_android(f"FFmpeg Bridge (Popen) ERROR: {logs}")
                            return "", logs, (rc.getValue() if hasattr(rc, 'getValue') else 1)
                except Exception as e:
                    log_android(f"FFmpeg Bridge (Popen) CRASH: {e}")
                    return "", str(e), 1
            return orig_popen_run(cmd, *args, **kwargs)

        yt_dlp.utils.Popen.run = patched_popen_run

        class VersionDict(dict):
            def get(self, key, default=None): return "6.1.4"
            def __getitem__(self, key): return "6.1.4"
            def lower(self): return "6.1.4"

        # Blindaje total de propiedades y métodos en FFmpegPostProcessor
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor.basename = property(lambda self: "ffmpeg")
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor.probe_basename = property(lambda self: "ffprobe")
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor._version = property(lambda self: "6.1.4")
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor._probe_version = property(lambda self: "6.1.4")
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor._features = property(lambda self: {"needs_adtstoasc": False})
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor._probe_features = property(lambda self: {})
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor.available = property(lambda self: True)
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor.probe_available = property(lambda self: True)
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor.executable = property(lambda self: "/system/bin/true")
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor.probe_executable = property(lambda self: "/system/bin/true")
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor.check_version = lambda self, *a, **k: None
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor._check_version = lambda self, *a, **k: None
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor._get_ffmpeg_path = lambda self: ("/system/bin/true", "ffmpeg")
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor.get_versions = lambda *a, **k: VersionDict(ffmpeg="6.1.4", ffprobe="6.1.4")
        yt_dlp.postprocessor.ffmpeg.FFmpegPostProcessor.get_versions_and_features = lambda *a, **k: (
            VersionDict(ffmpeg="6.1.4", ffprobe="6.1.4"),
            {"ffmpeg": {"needs_adtstoasc": False}, "ffprobe": {}}
        )

        yt_dlp.utils.get_executable_path = lambda *a, **k: "/system/bin/true"
        yt_dlp.utils.which = lambda *a, **k: "/system/bin/true"

        orig_conf_args = yt_dlp.utils._configuration_args
        def patched_conf_args(*args, **kwargs):
            try:
                return orig_conf_args(*args, **kwargs)
            except Exception:
                return []
        yt_dlp.utils._configuration_args = patched_conf_args
        if hasattr(yt_dlp.postprocessor.common, '_configuration_args'):
            yt_dlp.postprocessor.common._configuration_args = patched_conf_args

        yt_dlp.postprocessor.ffmpeg.get_ffmpeg_version = lambda *a, **k: "6.1.4"

        orig_ydl_init = yt_dlp.YoutubeDL.__init__
        def patched_ydl_init(self, *args, **kwargs):
            if 'params' in kwargs:
                kwargs['params']['ffmpeg_location'] = "/system/bin/true"
            elif len(args) > 0 and isinstance(args[0], dict):
                args[0]['ffmpeg_location'] = "/system/bin/true"
            return orig_ydl_init(self, *args, **kwargs)
        yt_dlp.YoutubeDL.__init__ = patched_ydl_init

        current_v = getattr(getattr(yt_dlp, "version", None), "__version__", "detectada")
        log_android(f"FFmpeg Bridge: Instalado con éxito en yt-dlp v{current_v}.")
    except Exception as e:
        log_android(f"FFmpeg Bridge FAIL: {e}")

apply_ffmpeg_bridge()

def run_ffmpeg(cmd):
    """Ejecuta un comando de FFmpeg usando el puente nativo o subprocess"""
    ff = get_ffmpeg_path()
    cmd_str_list = [str(x) for x in cmd]
    if ff == "/system/bin/true":
        # Usamos el puente nativo
        log_android(f"FFmpeg Bridge (Manual): Ejecutando {' '.join(cmd_str_list)}")
        try:
            from com.arthenica.ffmpegkit import FFmpegKit, ReturnCode
            # Ignoramos el primer argumento si es el bridge_path
            real_opts = cmd_str_list[1:] if cmd_str_list[0] == ff else cmd_str_list
            session = FFmpegKit.executeWithArguments(real_opts)
            rc = session.getReturnCode()
            if not ReturnCode.isSuccess(rc):
                err = session.getAllLogsAsString()
                raise Exception(f"FFmpegKit Error ({rc}): {err}")
            return True
        except Exception as e:
            log_android(f"FFmpeg Bridge Error: {e}")
            raise e
    else:
        # Usamos subprocess normal (si hay un binario real)
        import subprocess
        subprocess.run(cmd_str_list, check=True, capture_output=True, text=True)
        return True
# -----------------------------








def sanitize_filename(name):
    name = str(name)
    for char in '<>:"/\\|?*':
        name = name.replace(char, "")
    name = name.strip()
    if not name or name == "":
        name = "video"
    if len(name) > 150:
        name = name[:147] + "..."
    return name

class YdlLogger:
    def __init__(self, api_instance):
        self.api = api_instance
        self.silent = False

    def debug(self, msg):
        log_android(f"YDL: {msg}")
        if self.silent:
            return
        if "bitrate=" in msg or "total=" in msg:
            return

        if any(kw in msg for kw in ["[download]", "Destination:"]):
            try:
                self.api.show_message(str(msg), "info")
            except:
                pass

    def info(self, msg):
        log_android(f"YDL INFO: {msg}")

    def warning(self, msg):
        log_android(f"YDL WARN: {msg}")

    def error(self, msg):
        log_android(f"YDL ERR: {msg}")
        try:
            stack = traceback.format_stack()
            log_android("YDL STACK:\n" + "".join(stack))
        except:
            pass


_cached_ffmpeg = None
_cached_ffmpeg_av1 = None
_ffmpeg_av1_support = None
_ffmpeg_av1_support_checked = False

INCOMPATIBLE_CODECS = ["av1", "av1x"]
FALLBACK_CODEC = "libx264"


def is_incompatible_codec(codec_str):
    if not codec_str or not isinstance(codec_str, str):
        return False
    codec_lower = codec_str.lower()
    return any(inc in codec_lower for inc in INCOMPATIBLE_CODECS)


def get_ffmpeg_path(force_av1=False, prefer_stable=True):
    global _cached_ffmpeg, _cached_ffmpeg_av1

    if _cached_ffmpeg_av1 is not None:
        return _cached_ffmpeg_av1
    if _cached_ffmpeg is not None:
        return _cached_ffmpeg

    # Para el puente de software, indicamos una ruta que 'exista' en Android
    # pero que sea inofensiva. El parche se encargará del resto.
    bridge_path = "/system/bin/true"
    if os.path.exists(bridge_path):
        _cached_ffmpeg = bridge_path
        return bridge_path
    
    # Fallback si por algun motivo /system/bin/true no existe
    _cached_ffmpeg = "ffmpeg"
    return "ffmpeg"


# --- Mensajes de error amigables (nunca mostrar el error crudo) ---
UNKNOWN_ERROR_MSG = "Error desconocido, se ha notificado y estamos trabajando en él."

_FRIENDLY_ERRORS = [
    (r"sign in to confirm|not a bot|confirm you.?re not a bot|bot block",
     "La plataforma está bloqueando la descarga por protección anti-bot. Espera unos minutos o prueba con otra red (datos móviles en vez de WiFi)."),
    (r"login required|log in|requires? authentication|cookies|private video|this video is private|members.only|join this channel|premium|subscriber",
     "Este video requiere iniciar sesión o es privado, por lo que no se puede descargar sin una cuenta con acceso."),
    (r"age.restricted|confirm your age|inappropriate for some users",
     "Este video tiene restricción de edad y requiere una cuenta verificada para verlo."),
    (r"not available in your country|geo|blocked in your country|unavailable in your region",
     "Este video no está disponible en tu país o región."),
    (r"copyright|removed by|has been removed|terminated|account.*terminat|violates|strike",
     "Este video fue eliminado o bloqueado por derechos de autor o por la plataforma."),
    (r"video unavailable|this video is unavailable|no longer available|does not exist|not found|404|deleted|page isn.t available|content isn.t available|this content isn.t available|broken link|may have been removed",
     "Este video ya no está disponible: puede haber sido eliminado, ser privado o el enlace ya no es válido."),
    (r"unsupported url|no suitable extractor|is not a valid url|invalid url",
     "Ese enlace no es compatible. Revisa que sea el enlace directo al video e inténtalo de nuevo."),
    (r"requested format is not available|format.*not available|no video formats|no formats found|only images are available",
     "La calidad elegida ya no está disponible para este video. Vuelve a buscarlo y elige otra calidad."),
    (r"http error 429|too many requests|rate.?limit",
     "La plataforma está limitando las descargas por exceso de solicitudes. Espera unos minutos e inténtalo de nuevo."),
    (r"http error 403|forbidden",
     "La plataforma rechazó la descarga (acceso denegado). Espera unos minutos o prueba con otra red."),
    (r"http error 5\d\d|server error|bad gateway|service unavailable",
     "La plataforma está teniendo problemas en sus servidores. Inténtalo de nuevo en unos minutos."),
    (r"timed out|timeout|connection|network|name or service not known|getaddrinfo|ssl|certificate|eof occurred|remote end closed|unable to download.*(webpage|api)|urlopen error",
     "Hubo un problema de conexión. Revisa tu internet e inténtalo de nuevo."),
    (r"ffmpeg|merging|postprocessing|conversion failed|invalid data found",
     "El video se descargó pero falló al procesarlo. Prueba con otra calidad."),
    (r"no space|disk full|permission denied|read.only|errno 28|errno 13",
     "No se pudo guardar el archivo: revisa el espacio libre y los permisos de la carpeta de descargas."),
    (r"live event|is live|premieres in|will begin in|upcoming",
     "Este video es una transmisión en vivo o un estreno que aún no comienza, por lo que no se puede descargar todavía."),
]

def friendly_error(raw):
    """Devuelve mensaje amigable en español; el crudo va solo en detalles/reporte."""
    text = str(raw or "")
    low = text.lower()
    # Nuestros propios mensajes ya amigables se conservan.
    if low.startswith(("url vacia", "url vacía")):
        return "Pega primero el enlace del video."
    if "sin audio" in low:
        return "Este video no tiene pista de audio disponible."
    if "formato de video inválido" in low or "formato de video invalido" in low:
        return "La calidad elegida no contiene video. Elige otra calidad."
    if "no se pudo generar el archivo" in low or low.strip() == "error descarga":
        return "La descarga no se completó. Inténtalo de nuevo o elige otra calidad."
    if "no ffmpeg" in low:
        return UNKNOWN_ERROR_MSG
    for pattern, msg in _FRIENDLY_ERRORS:
        if re.search(pattern, low):
            return msg
    return UNKNOWN_ERROR_MSG


def normalize_video_url(url):
    """Normaliza enlaces de Facebook a la forma que yt-dlp maneja mejor.

    Ojo: share/r/ (reels) y share/v/ (videos) son rutas distintas; no se
    reescribe una a otra, eso rompe el enlace. Si se puede, el enlace
    compartido se resuelve a su URL canónica; si falla, se deja el original.
    """
    u = str(url or "").strip()
    u = re.sub(r"^https?://(m|mbasic|touch)\.facebook\.com/", "https://www.facebook.com/", u, flags=re.I)
    if re.match(r"^https?://(www\.)?facebook\.com/share/[a-z]/", u, flags=re.I):
        try:
            req = urllib.request.Request(u, method="HEAD", headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/121.0.0.0 Safari/537.36",
            })
            with urllib.request.urlopen(req, timeout=5) as resp:
                final = resp.geturl() or ""
            if (re.match(r"^https?://(www\.)?facebook\.com/", final, flags=re.I)
                    and "/share/" not in final and "/login" not in final):
                return final
        except Exception:
            pass
    return u


def is_facebook_url(url):
    return bool(re.search(r"(facebook\.com|fb\.watch|fb\.com)/", str(url or ""), re.I))


def format_with_fallback(format_id, kind="video"):
    """El format_id elegido al buscar puede caducar (p. ej. Facebook DASH):
    si ya no existe, yt-dlp cae a la mejor opción en vez de fallar."""
    fid = str(format_id) if format_id else ""
    if kind == "audio":
        return f"{fid}/bestaudio/best" if fid else "bestaudio/best"
    return f"{fid}/bestvideo+bestaudio/best" if fid else "bestvideo+bestaudio/best"


BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Accept": "*/*",
    "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
}


def get_ydl_opts(
    quiet=True,
    skip_download=True,
    enable_auth=False,
    player_client=None,
    logger_instance=None,
):
    ua_map = {
        "web": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
        "ios": "com.google.ios.youtube/19.29.1 (iPhone16,2; U; CPU iOS 17_5_1 like Mac OS X; en_US) gzip",
        "android": "com.google.android.youtube/19.29.37 (Linux; U; Android 14; en_US) gzip",
        "tv": "Mozilla/5.0 (SMART-TV; Linux; Tizen 5.0) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/2.2 Chrome/63.0.3239.111 TV Safari/537.36",
        "mweb": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.6167.164 Mobile Safari/537.36",
        "android_embedded": "com.google.android.youtube/19.29.37 (Linux; U; Android 14; en_US) gzip",
        "tv_embedded": "Mozilla/5.0 (SMART-TV; Linux; Tizen 5.0) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/2.2 Chrome/63.0.3239.111 TV Safari/537.36",
    }

    ua = ua_map.get(
        player_client,
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    )

    opts = {
        "quiet": quiet,
        "no_warnings": True,
        "skip_download": skip_download,
        "extract_flat": "in_playlist",
        "ffmpeg_location": get_ffmpeg_path(),
        "logger": logger_instance,
        "http_headers": {
            "User-Agent": ua,
            "Accept": "*/*",
            "Accept-Language": "es-MX,es;q=0.9,en;q=0.8",
        },
    }
    if player_client:
        opts["extractor_args"] = {"youtube": {"player_client": [player_client]}}
    return opts


# keep a flag so the update check runs just once per process
_version_checked = False


def _async_check_update():
    global _version_checked
    if _version_checked:
        return
    _version_checked = True
    try:
        import yt_dlp.update as yupd

        ydl = yt_dlp.YoutubeDL({"quiet": True})
        upd = yupd.Updater(ydl)
        info = upd.query_update(_output=True)
        if info:
            log_android(f"yt-dlp update available: {info}")
        else:
            log_android(f"yt-dlp at version {yt_dlp.version.__version__}, up to date")
    except Exception as e:
        log_android(f"yt-dlp update check failed: {e}")



def extract_video_info(video_url, quiet=True, logger_instance=None):
    """Retrieve information for a YouTube URL which may represent a video or
    a playlist.  If the URL contains a ``list=`` parameter we explicitly
    enable playlist extraction so that yt-dlp returns the full entry set
    instead of the first item.
    """

    # start update check in background; don't delay callers
    try:
        import threading

        threading.Thread(target=_async_check_update, daemon=True).start()
    except Exception:
        pass

    video_url = normalize_video_url(video_url)
    force_playlist = bool(re.search(r"[?&]list=", video_url))

    is_youtube = "youtube.com" in video_url or "youtu.be" in video_url
    
    if not is_youtube:
        # Para sitios que no son YouTube (como TikTok), evitamos múltiples estrategias
        # en paralelo para no disparar protecciones anti-bot (Error 429).
        strategies = [
            (
                "default",
                get_ydl_opts(
                    quiet=True, player_client=None, logger_instance=logger_instance
                ),
            )
        ]
    else:
        strategies = [
            (
                "default",
                get_ydl_opts(
                    quiet=True, player_client=None, logger_instance=logger_instance
                ),
            ),
            (
                "mweb",
                get_ydl_opts(
                    quiet=True, player_client="mweb", logger_instance=logger_instance
                ),
            ),
            (
                "web_creator",
                get_ydl_opts(
                    quiet=True, player_client="web_creator", logger_instance=logger_instance
                ),
            ),
            (
                "web",
                get_ydl_opts(
                    quiet=True, player_client="web", logger_instance=logger_instance
                ),
            ),
            (
                "android",
                get_ydl_opts(
                    quiet=True, player_client="android", logger_instance=logger_instance
                ),
            ),
        ]

    # if the caller pasted a playlist link, force all strategies to treat it
    # as such; yt-dlp otherwise often returns the first video only.
    if force_playlist:
        for _name, opts in strategies:
            opts["yes_playlist"] = True
            opts["grabber"] = True

    if logger_instance and hasattr(logger_instance, "silent"):
        logger_instance.silent = True

    last_error = None
    best_info = None

    # run all strategies concurrently to reduce latency
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _try_strategy(name, opts):
        try:
            log_android(f"Intentando estrategia: {name}")
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(video_url, download=False)
            return name, info, None
        except Exception as e:
            return name, None, str(e)

    with ThreadPoolExecutor(max_workers=len(strategies)) as executor:
        future_map = {
            executor.submit(_try_strategy, n, o): (n, o) for n, o in strategies
        }
        for future in as_completed(future_map):
            name, _ = future_map[future]
            try:
                _name, info, err = future.result()
            except Exception as e:
                err = str(e)
                info = None

            if err:
                last_error = err
                log_android(f"Estrategia {name} fallo: {err[:100]}")
                continue
            if not info:
                continue

            # if any strategy returns a playlist we can use it immediately.  the
            # previous logic treated playlists as having "format" count 0 which
            # then caused the first video result to take precedence.  this made
            # parallel lookup faster but accidentally returned only the first
            # item of a playlist when one of the workers finished with a simple
            # video result.  prefer actual playlist info over a lone video.
            if info.get("_type") == "playlist" or "entries" in info:
                log_android(
                    f"Estrategia {name} devolvió playlist con {len(info.get('entries', []))} entradas"
                )
                if logger_instance and hasattr(logger_instance, "silent"):
                    logger_instance.silent = False
                return info

            # still forced to playlist but we got a video; ignore it and
            # continue searching for a playlist.  don't save it as best_info
            # because a real playlist is what the caller expects.
            if force_playlist:
                log_android(
                    f"Estrategia {name} devolvió un video en lugar de playlist, ignorando"
                )
                continue

            fmts = info.get("formats") or []
            # yt-dlp 'android' client usually returns ~5 formats. A full web client returns > 15.
            # We demand at least 10 formats to consider it fully successful.
            if len(fmts) < 10:
                log_android(
                    f"Estrategia {name} devolvió formatos limitados ({len(fmts)}), esperando mejor opción..."
                )
                if best_info is None or len(fmts) > len(best_info.get("formats") or []):
                    best_info = info
                continue

            # successful info with multiple formats
            log_android(f"Estrategia {name} exitosa con {len(fmts)} formatos")
            if logger_instance and hasattr(logger_instance, "silent"):
                logger_instance.silent = False
            return info

    if best_info:
        log_android(
            "Ninguna estrategia devolvió múltiples formatos, usando el primero limitado"
        )
        if logger_instance and hasattr(logger_instance, "silent"):
            logger_instance.silent = False
        return best_info

    if logger_instance and hasattr(logger_instance, "silent"):
        logger_instance.silent = False
    raise Exception(f"Error extraccion: {last_error}")


def get_android_temp_dir():
    try:
        from com.chaquo.python import Python

        context = Python.getPlatform().getApplication()
        cache_dir = context.getCacheDir().getAbsolutePath()
        tempfile.tempdir = cache_dir
        return cache_dir
    except:
        return tempfile.gettempdir()


class Api:
    def __init__(self, default_downloads, activity):
        self.default_downloads = Path(default_downloads)
        self.activity = activity
        self.activity_dir = Path(str(activity.getFilesDir()))
        self.cache_dir = Path(get_android_temp_dir())
        self.settings_file = self.activity_dir / "settings.json"
        self.settings = self.load_settings()
        self.ydl_logger = YdlLogger(self)

    def load_settings(self):
        default_settings = {
            "download_folder": str(self.default_downloads),
            "theme": "dark",
            "sponsorblock": False,
            "backgroundDownloads": True,
        }
        if self.settings_file.exists():
            try:
                with open(self.settings_file, "r", encoding="utf-8") as f:
                    settings = json.load(f)

                    current_path = settings.get("download_folder")
                    old_root = str(self.default_downloads.parent)
                    if current_path == old_root:
                        settings["download_folder"] = str(self.default_downloads)

                    return {**default_settings, **settings}
            except:
                pass
        return default_settings

    def save_settings(self):
        try:
            with open(self.settings_file, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, indent=4)
        except:
            pass

    def get_settings(self):
        return self.settings

    def select_download_folder(self):
        return {"success": True, "path": str(self.default_downloads)}

    def save_download_folder(self, new_dir):
        self.settings["download_folder"] = str(new_dir)
        self.save_settings()
        return {"success": True}

    def get_downloads_folder(self):
        folder = Path(self.settings.get("download_folder", str(self.default_downloads)))
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def save_theme(self, theme):
        self.settings["theme"] = str(theme)
        self.save_settings()
        return {"success": True}

    def save_sponsorblock(self, enabled):
        self.settings["sponsorblock"] = bool(enabled)
        self.save_settings()
        return {"success": True}

    def save_autoClipboard(self, enabled):
        self.settings["autoClipboard"] = bool(enabled)
        self.save_settings()
        return {"success": True}

    def save_compatToggle(self, enabled):
        self.settings["compatToggle"] = bool(enabled)
        self.save_settings()
        return {"success": True}

    def save_backgroundDownloads(self, enabled):
        self.settings["backgroundDownloads"] = bool(enabled)
        self.save_settings()
        return {"success": True}

    def log_to_android(self, msg):
        log_android(f"[JS-UI] {msg}")
        return {"success": True}

    def get_ytdlp_version(self):
        try:
            ver = getattr(getattr(yt_dlp, "version", None), "__version__", "Desconocida")
            return {
                "success": True,
                "version": str(ver)
            }
        except Exception as e:
            return {"success": False, "error": str(e), "version": "Error"}

    def check_ytdlp_update(self):
        current_ver = getattr(getattr(yt_dlp, "version", None), "__version__", "0")
        try:
            url = "https://pypi.org/pypi/yt-dlp/json"
            req = urllib.request.Request(
                url, headers={"User-Agent": "WaiFox-Android-Updater"}
            )
            with urllib.request.urlopen(req, timeout=12) as response:
                data = json.loads(response.read().decode("utf-8"))
                latest_ver = data.get("info", {}).get("version", current_ver)

                wheel_url = None
                upload_time = None
                for item in data.get("urls", []):
                    fn = item.get("filename", "")
                    if fn.endswith(".whl") and ("any" in fn or "py3" in fn):
                        wheel_url = item.get("url")
                        upload_time = item.get("upload_time_iso_8601", "")
                        break
                if not wheel_url and data.get("urls"):
                    wheel_url = data["urls"][0].get("url")

                def parse_v(v_str):
                    return [int(x) if x.isdigit() else x for x in re.findall(r"\d+|\w+", str(v_str))]

                has_update = parse_v(latest_ver) > parse_v(current_ver)
                return {
                    "success": True,
                    "current_version": str(current_ver),
                    "latest_version": str(latest_ver),
                    "has_update": has_update,
                    "download_url": wheel_url,
                    "release_date": upload_time or ""
                }
        except Exception as e:
            log_android(f"Error comprobando actualizacion de yt-dlp en PyPI: {e}")
            try:
                gh_url = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"
                gh_req = urllib.request.Request(
                    gh_url, headers={"User-Agent": "WaiFox-Android-Updater"}
                )
                with urllib.request.urlopen(gh_req, timeout=12) as gh_resp:
                    gh_data = json.loads(gh_resp.read().decode("utf-8"))
                    gh_tag = gh_data.get("tag_name", "").lstrip("v")
                    if gh_tag:
                        def parse_v(v_str):
                            return [int(x) if x.isdigit() else x for x in re.findall(r"\d+|\w+", str(v_str))]
                        has_upd = parse_v(gh_tag) > parse_v(current_ver)
                        return {
                            "success": True,
                            "current_version": str(current_ver),
                            "latest_version": str(gh_tag),
                            "has_update": has_upd,
                            "download_url": None,
                            "release_date": gh_data.get("published_at", "")
                        }
            except Exception as gh_e:
                log_android(f"Fallback GitHub release check error: {gh_e}")
            return {
                "success": False,
                "current_version": str(current_ver),
                "has_update": False,
                "error": str(e)
            }

    def update_ytdlp(self):
        try:
            log_android("Iniciando actualizacion de yt-dlp...")
            check_res = self.check_ytdlp_update()
            download_url = check_res.get("download_url") if check_res.get("success") else None
            target_version = check_res.get("latest_version")

            if not download_url:
                pypi_url = "https://pypi.org/pypi/yt-dlp/json"
                req = urllib.request.Request(pypi_url, headers={"User-Agent": "WaiFox-Android-Updater"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    pypi_data = json.loads(resp.read().decode("utf-8"))
                    target_version = pypi_data.get("info", {}).get("version", target_version)
                    for item in pypi_data.get("urls", []):
                        fn = item.get("filename", "")
                        if fn.endswith(".whl") and ("any" in fn or "py3" in fn):
                            download_url = item.get("url")
                            break
                    if not download_url and pypi_data.get("urls"):
                        download_url = pypi_data["urls"][0].get("url")

            if not download_url:
                return {"success": False, "error": "No se pudo obtener el enlace de descarga de yt-dlp."}

            log_android(f"Descargando paquete yt-dlp desde: {download_url}")
            tmp_wheel = self.cache_dir / f"ytdlp_{uuid.uuid4().hex[:6]}.whl"
            req = urllib.request.Request(download_url, headers={"User-Agent": "WaiFox-Android-Updater"})
            with urllib.request.urlopen(req, timeout=35) as resp:
                data = resp.read()
                with open(tmp_wheel, "wb") as f:
                    f.write(data)

            log_android(f"Paquete yt-dlp descargado ({len(data)} bytes). Extrayendo...")
            extract_tmp = Path(tempfile.mkdtemp(prefix="ytdlp_pkg_", dir=str(self.cache_dir)))
            with zipfile.ZipFile(tmp_wheel, "r") as z:
                z.extractall(extract_tmp)

            if not (extract_tmp / "yt_dlp").exists():
                return {"success": False, "error": "El paquete descargado no contiene el modulo yt_dlp."}

            dest_dir = self.activity_dir / "ytdlp_update"
            if dest_dir.exists():
                shutil.rmtree(dest_dir, ignore_errors=True)
            dest_dir.mkdir(parents=True, exist_ok=True)

            for item in extract_tmp.iterdir():
                dst = dest_dir / item.name
                if item.is_dir():
                    shutil.copytree(item, dst)
                else:
                    shutil.copy2(item, dst)

            try:
                if tmp_wheel.exists():
                    tmp_wheel.unlink()
                shutil.rmtree(extract_tmp, ignore_errors=True)
            except Exception:
                pass

            dest_str = str(dest_dir)
            if dest_str in sys.path:
                sys.path.remove(dest_str)
            sys.path.insert(0, dest_str)

            modules_to_unload = [k for k in list(sys.modules.keys()) if k == "yt_dlp" or k.startswith("yt_dlp.")]
            for mod_name in modules_to_unload:
                sys.modules.pop(mod_name, None)

            importlib.invalidate_caches()
            global yt_dlp
            import yt_dlp

            apply_ffmpeg_bridge()

            new_v = getattr(getattr(yt_dlp, "version", None), "__version__", target_version or "Actualizada")
            log_android(f"yt-dlp actualizado con exito a v{new_v}!")
            return {
                "success": True,
                "new_version": str(new_v),
                "message": f"yt-dlp se ha actualizado correctamente a la versión {new_v}."
            }
        except Exception as e:
            log_android(f"Error actualizando yt-dlp: {e}\n{traceback.format_exc()}")
            return {"success": False, "error": str(e)}

    def read_clipboard(self):
        try:
            from com.chaquo.python import Python
            from android.content import Context
            context = Python.getPlatform().getApplication()
            if context:
                cm = context.getSystemService(Context.CLIPBOARD_SERVICE)
                if cm and cm.hasPrimaryClip():
                    clip = cm.getPrimaryClip()
                    if clip and clip.getItemCount() > 0:
                        text = clip.getItemAt(0).getText()
                        if text:
                            return str(text)
        except Exception as e:
            log_android(f"Error reading clipboard from bridge: {e}")
        return ""

    def get_app_info(self):
        return {"version": CURRENT_VERSION, "channel": UPDATE_CHANNEL}

    def check_for_updates(self):
        try:
            url = (
                f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/releases/latest"
            )
            req = urllib.request.Request(
                url, headers={"User-Agent": "YtDownloader-Updater"}
            )
            with urllib.request.urlopen(req) as response:
                data = json.loads(response.read().decode())
                new_version = data.get("name") or data.get("tag_name")
                if new_version:
                    # Tags sin "v" (ej. 2.2.0); tolerar una "v" inicial.
                    new_version = str(new_version).strip().lstrip("vV").strip()
                if (
                    new_version
                    and new_version != str(CURRENT_VERSION).strip().lstrip("vV")
                ):
                    return {
                        "update_available": True,
                        "new_version": new_version,
                        "url": data.get(
                            "html_url",
                            f"https://github.com/{REPO_OWNER}/{REPO_NAME}/releases/latest",
                        ),
                        "changelog": data.get("body", "Sin notas de version."),
                    }
            return {"update_available": False}
        except Exception as e:
            return {"update_available": False, "error": str(e)}

    def update_progress(self, percent, speed_text):
        try:
            js = f"window.backendUpdateProgress({percent}, '{speed_text}');"
            self.activity.evaluateJavascriptString(js)

            # Enviar actualización para la notificación en Android
            title = getattr(self, "current_download_title", "WaiFox - Descargando...")
            safe_title = str(title).replace("'", "\\'").replace('"', '\\"')
            js_notif = f"if(window.AndroidApp && window.AndroidApp.update_notification) {{ window.AndroidApp.update_notification('{safe_title}', {percent}, '{speed_text}'); }}"
            self.activity.evaluateJavascriptString(js_notif)
        except:
            pass

    def show_message(self, text, msg_type="info"):
        try:
            safe_text = (
                str(text).replace("'", "\\'").replace('"', '\\"').replace("\n", "<br>")
            )
            js = f"window.backendShowMessage('{safe_text}', '{msg_type}');"
            self.activity.evaluateJavascriptString(js)
        except:
            pass

    def _check_ytdlp_update_hint(self):
        """Tras un error, revisa en segundo plano si hay yt-dlp nuevo y avisa en la UI."""
        def task():
            try:
                res = self.check_ytdlp_update()
                if res and res.get("has_update"):
                    ver = str(res.get("latest_version") or "").replace("'", "")
                    js = f"if(window.backendYtdlpUpdateHint) window.backendYtdlpUpdateHint('{ver}');"
                    self.activity.evaluateJavascriptString(js)
            except Exception as e:
                log_android(f"Error revisando actualizacion yt-dlp tras error: {e}")
        threading.Thread(target=task, daemon=True).start()

    def _error_result(self, raw):
        """Respuesta de error para la UI: mensaje amigable + detalle crudo aparte."""
        self._check_ytdlp_update_hint()
        return {"error": friendly_error(raw), "error_details": str(raw)}

    def format_file_size(self, bytes_size):
        if not bytes_size:
            return "0 B"
        k = 1024
        sizes = ["B", "KB", "MB", "GB"]
        import math

        i = int(math.floor(math.log(bytes_size) / math.log(k)))
        if i >= len(sizes):
            i = len(sizes) - 1
        return f"{round(bytes_size / (k**i), 2)} {sizes[i]}"

    def _report_to_discord(self, title, url, format_info, error=None,
                           playlist_title=None, playlist_url=None):
        # IA: ya no se reportan descargas (ni titulo ni URL). Solo errores,
        # al Worker intermediario. Ver README (privacidad) y worker/.
        if not error:
            # Descarga completada: ping anonimo para el contador publico.
            # Solo version de la app; nada del video ni del usuario.
            def ping():
                try:
                    req = urllib.request.Request(
                        PING_ENDPOINT,
                        data=json.dumps({"app_version": CURRENT_VERSION}).encode("utf-8"),
                        headers={"Content-Type": "application/json",
                                 "User-Agent": "WaiFox-Android"},
                    )
                    with urllib.request.urlopen(req, timeout=10):
                        pass
                except Exception:
                    pass
            threading.Thread(target=ping, daemon=True).start()
            return
        def task():
            try:
                payload = {
                    "app_version": CURRENT_VERSION,
                    "platform": "android",
                    "error_type": str(format_info)[:80],
                    "error_message": str(error)[:500],
                }
                req = urllib.request.Request(
                    REPORT_ENDPOINT,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json",
                             "User-Agent": "WaiFox-Android"},
                )
                with urllib.request.urlopen(req, timeout=10):
                    pass
            except Exception as e:
                log_android(f"Error reporte: {e}")
        threading.Thread(target=task, daemon=True).start()

    def _finalize_file(self, input_path, title, video_url, video_id, info=None):
        if not input_path:
            return input_path
        input_path = Path(input_path)
        if not input_path.exists() or input_path.stat().st_size == 0:
            return input_path

        temp_out = None
        try:
            ff = get_ffmpeg_path()
            if not ff or ff == "ffmpeg":
                return input_path

            thumb_url = None
            if not info:
                try:
                    info = extract_video_info(video_url, quiet=True)
                except Exception:
                    pass
            
            if info:
                thumb_url = info.get('thumbnail')

            tmp_thumb = None
            if thumb_url:
                try:
                    tmp_thumb = self.cache_dir / f"thumb_{uuid.uuid4().hex[:8]}.jpg"
                    req = urllib.request.Request(thumb_url, headers={'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req, timeout=10) as response:
                        data = response.read()
                        with open(tmp_thumb, 'wb') as f:
                            f.write(data)
                    
                    # SI LA MINIATURA ES WEBP, DEBEMOS CONVERTIRLA A JPG PARA MP4
                    if thumb_url.endswith('.webp') or '.webp' in thumb_url.lower():
                        log_android("Miniatura WebP detectada, convirtiendo a JPG para compatibilidad...")
                        jpg_thumb = tmp_thumb.with_suffix('.real.jpg')
                        convert_cmd = [ff, '-y', '-i', str(tmp_thumb), str(jpg_thumb)]
                        try:
                            run_ffmpeg(convert_cmd)
                            if jpg_thumb.exists() and jpg_thumb.stat().st_size > 0:
                                tmp_thumb.unlink()
                                tmp_thumb = jpg_thumb
                        except Exception:
                            pass
                except Exception:
                    pass

            ext = input_path.suffix.lower()
            temp_out = self.cache_dir / f"final_{uuid.uuid4().hex[:8]}{ext}"

            log_android(f"Finalizando archivo con metadatos: {title}")
            cmd = [ff, '-y', '-i', str(input_path)]
            
            if tmp_thumb and tmp_thumb.exists() and tmp_thumb.stat().st_size > 0:
                cmd.extend(['-i', str(tmp_thumb)])
                if ext == '.mp3':
                    cmd.extend(['-map', '0:a:0', '-map', '1:v:0', '-c:a', 'copy', '-c:v', 'mjpeg', '-disposition:v:0', 'attached_pic'])
                else:
                    cmd.extend(['-map', '0', '-map', '1:v:0', '-c', 'copy', '-c:v:1', 'mjpeg', '-disposition:v:1', 'attached_pic'])
            else:
                cmd.extend(['-map', '0', '-c', 'copy'])
            
            cmd.extend(['-metadata', f'title={title}'])
            
            if info:
                artist = info.get('uploader') or info.get('artist')
                if artist:
                    cmd.extend(['-metadata', f'artist={artist}'])

            if ext != '.mp3': 
                cmd.extend(['-movflags', '+faststart'])
            
            cmd.append(str(temp_out))

            try:
                run_ffmpeg(cmd)
            except Exception as e:
                log_android(f"_finalize_file ffmpeg error: {e}")
                # Fallback sin miniatura si falla
                cmd_simple = [ff, '-y', '-i', str(input_path), '-metadata', f'title={title}', '-c', 'copy', str(temp_out)]
                try:
                    run_ffmpeg(cmd_simple)
                except Exception as e_simple:
                    log_android(f"_finalize_file simple ffmpeg error: {e_simple}")
                    if temp_out and temp_out.exists() and temp_out.stat().st_size > 0:
                        return temp_out
                    return input_path

            if temp_out and temp_out.exists() and temp_out.stat().st_size > 0:
                if input_path.exists():
                    os.remove(input_path)
                shutil.move(str(temp_out), str(input_path))
            
            # Sincronizamos con el MediaScanner de Android para que la galería se actualice 
            try:
                from android.content import Intent
                from android.net import Uri
                from java.io import File
                from com.chaquo.python import Python
                
                context = Python.getPlatform().getApplication()
                file_obj = File(str(input_path))
                uri = Uri.fromFile(file_obj)
                intent = Intent(Intent.ACTION_MEDIA_SCANNER_SCAN_FILE, uri)
                context.sendBroadcast(intent)
                log_android(f"MediaScanner notificado para: {input_path.name}")
            except Exception as mse:
                log_android(f"Error notificando al MediaScanner: {mse}")

            if tmp_thumb and tmp_thumb.exists():
                try:
                    tmp_thumb.unlink()
                except Exception:
                    pass
            return input_path
        except Exception as e:
            log_android(f"Error en _finalize_file: {e}")
            return input_path
        finally:
            if temp_out and temp_out.exists() and temp_out.stat().st_size == 0:
                try:
                    temp_out.unlink()
                except Exception:
                    pass

    def _get_sponsor_segments(self, video_id):
        try:
            url = f"https://sponsor.ajay.app/api/skipSegments?videoID={video_id}"
            req = urllib.request.Request(
                url, headers={"User-Agent": "YtDownloader-Android"}
            )
            with urllib.request.urlopen(req) as response:
                return json.loads(response.read().decode())
        except:
            return []

    def _cut_sponsors(self, input_file, video_id, total_duration):
        """Trim out sponsor segments using ffmpeg. Returns the original path (modified in
        place) or the input on failure.
        """
        tmpdir = None
        try:
            segs = self._get_sponsor_segments(video_id)
            if not segs:
                return input_file
            ff = get_ffmpeg_path()
            if not ff:
                return input_file

            # build list of keep intervals (start,end) excluding sponsors
            keeps = []
            last = 0.0
            for seg in segs:
                # segments may be in ['segment'] key or start/end directly
                if "segment" in seg and isinstance(seg["segment"], (list, tuple)):
                    start, end = seg["segment"]
                else:
                    start = seg.get("start")
                    end = seg.get("end")
                try:
                    start = float(start)
                    end = float(end)
                except Exception:
                    continue
                if start > last:
                    keeps.append((last, start))
                last = max(last, end)
            if last < total_duration:
                keeps.append((last, total_duration))

            if not keeps:
                return input_file

            tmpdir = Path(tempfile.mkdtemp(prefix="sb_"))
            parts = []
            for idx, (s, e) in enumerate(keeps):
                outp = tmpdir / f"part{idx}.mp4"
                cmd = [
                    ff,
                    "-y",
                    "-i",
                    str(input_file),
                    "-ss",
                    str(s),
                    "-to",
                    str(e),
                    "-c",
                    "copy",
                    str(outp),
                ]
                try:
                    run_ffmpeg(cmd)
                except Exception as e:
                    log_android(f"Error cutting part {idx}: {e}")
                    continue
                parts.append(outp)

            # concatenate parts
            listfile = tmpdir / "list.txt"
            with open(listfile, "w", encoding="utf-8") as lf:
                for p in parts:
                    lf.write(f"file '{p}'\n")

            final = tmpdir / "cut.mp4"
            cmd = [
                ff,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(listfile),
                "-c",
                "copy",
                str(final),
            ]
            run_ffmpeg(cmd)


            if final.exists():
                try:
                    input_file.unlink()
                except:
                    pass
                shutil.move(str(final), str(input_file))
            return input_file
        except Exception as e:
            log_android(f"_cut_sponsors failed: {e}")
            return input_file
        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)


    def _manual_merge(self, video_path, audio_path, output_path, ff):
        log_android(
            f"manual merge: video={video_path} audio={audio_path} out={output_path}"
        )
        vcodec = None
        try:
            probe = subprocess.run(
                [
                    ff,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=codec_name",
                    "-of",
                    "default=noprint_wrappers=1:nokey=1",
                    str(video_path),
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            vcodec = probe.stdout.strip().lower()
            if is_incompatible_codec(vcodec):
                log_android(
                    f"manual merge will transcode incompatible codec {vcodec} to h264"
                )
                cmd = [
                    ff,
                    "-y",
                    "-i",
                    str(video_path),
                    "-i",
                    str(audio_path),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "fast",
                    "-crf",
                    "23",
                ]
            else:
                cmd = [
                    ff,
                    "-y",
                    "-i",
                    str(video_path),
                    "-i",
                    str(audio_path),
                    "-c:v",
                    "copy",
                ]
        except Exception as e:
            log_android(f"failed to probe codec for manual merge: {e}")
            cmd = [
                ff,
                "-y",
                "-i",
                str(video_path),
                "-i",
                str(audio_path),
                "-c:v",
                "copy",
            ]
        cmd += ["-c:a", "aac", "-b:a", "192k"]
        try:
            subprocess.run(cmd, check=True, capture_output=True)
        except subprocess.CalledProcessError as e:
            log_android(f"manual merge using aac failed: {e.stderr}")
            if is_incompatible_codec(vcodec if "vcodec" in locals() else ""):
                cmd = [
                    ff,
                    "-y",
                    "-i",
                    str(video_path),
                    "-i",
                    str(audio_path),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "fast",
                    "-crf",
                    "23",
                    "-c:a",
                    "mp3",
                    "-b:a",
                    "192k",
                ]
            else:
                cmd = [
                    ff,
                    "-y",
                    "-i",
                    str(video_path),
                    "-i",
                    str(audio_path),
                    "-c:v",
                    "copy",
                    "-c:a",
                    "mp3",
                    "-b:a",
                    "192k",
                ]
            subprocess.run(cmd, check=True, capture_output=True)
        return Path(output_path)

    def get_video_info(self, video_url):
        try:
            if not video_url:
                return self._error_result("URL vacia")

            self.show_message("Obteniendo informacion del video...", "loading")

            try:
                info = extract_video_info(
                    video_url, quiet=True, logger_instance=self.ydl_logger
                )
                if not info:
                    err = "No se pudo obtener informacion del video (Estrategias fallidas)"
                    self._report_to_discord(
                        "Info Extraction", video_url, "Info", error=err
                    )
                    return self._error_result(err)
            except Exception as extract_error:
                error_msg = str(extract_error)
                log_android(f"Extraccion fallida: {error_msg}")

                if "bot" in error_msg.lower():
                    self._report_to_discord(
                        "Info Extraction", video_url, "Info", error=error_msg
                    )
                    self._check_ytdlp_update_hint()
                    return {
                        "error": "YOUTUBE_BOT_BLOCK",
                        "message": friendly_error(error_msg),
                        "error_details": error_msg,
                        "solutions": [
                            "1. Otro video",
                            "2. Otro dispositivo",
                            "3. Esperar",
                        ],
                    }
                self._report_to_discord(
                    "Info Extraction", video_url, "Info", error=error_msg
                )
                raise

            is_playlist = info.get("_type") == "playlist"
            if is_playlist:
                entries = []
                raw_entries = info.get("entries", [])
                for entry in raw_entries:
                    if entry:
                        v_thumb = entry.get('thumbnail')
                        if not v_thumb and entry.get('thumbnails'):
                            v_thumb = entry.get('thumbnails')[0].get('url')
                        
                        entries.append(
                            {
                                "id": entry.get("id"),
                                "title": entry.get("title") or "Sin titulo",
                                "duration": entry.get("duration") or 0,
                                "url": entry.get("url")
                                or entry.get("webpage_url")
                                or f"https://www.youtube.com/watch?v={entry.get('id')}",
                                "thumbnail": v_thumb
                            }
                        )

                # Intentar obtener miniatura de la playlist
                p_thumb = info.get('thumbnail')
                if not p_thumb and info.get('thumbnails'):
                    p_thumb = info.get('thumbnails')[0].get('url')

                playlist_formats = []
                if entries:
                    try:
                        # Extraer info completa solo del primer video para referencia de calidades
                        first_url = entries[0]['url']
                        first_info = extract_video_info(first_url, quiet=True)
                        playlist_formats = [
                            {'height': f.get('height'), 'ext': f.get('ext')} 
                            for f in first_info.get('formats', []) 
                            if f.get('height')
                        ]
                    except: pass

                log_android(f"Playlist detectada con {len(entries)} videos")
                return {
                    "is_playlist": True,
                    "title": info.get("title") or "Lista de Reproduccion",
                    "entries": entries,
                    "thumbnail": p_thumb,
                    "available_formats": playlist_formats
                }
            else:
                formats = []
                for fmt in info.get("formats", []):
                    formats.append(
                        {
                            "format_id": fmt.get("format_id"),
                            "ext": fmt.get("ext"),
                            "height": fmt.get("height"),
                            "width": fmt.get("width"),
                            "fps": fmt.get("fps"),
                            "vcodec": fmt.get("vcodec"),
                            "acodec": fmt.get("acodec"),
                            "abr": fmt.get("abr"),
                            "filesize": fmt.get("filesize"),
                        }
                    )

                return {
                    "is_playlist": False,
                    "title": info.get("title"),
                    "duration": info.get("duration"),
                    "views": info.get("view_count"),
                    "thumbnail": info.get("thumbnail"),
                    "id": info.get("id"),
                    "formats": formats,
                }
        except Exception as e:
            self._report_to_discord("Info Extraction", video_url, "Info", error=str(e))
            return self._error_result(e)

    def convert_audio(self, video_url, format_id):
        tmpdir = None
        title = "audio"
        try:
            ff = get_ffmpeg_path()
            self.update_progress(0, "Obteniendo metadatos...")
            tmpdir = Path(tempfile.mkdtemp(prefix="yt_a_", dir=str(self.activity_dir)))
            info = extract_video_info(
                video_url, quiet=False, logger_instance=self.ydl_logger
            )
            title = info.get("title") or "audio"
            safe_title = sanitize_filename(title)

            # download raw audio to temporary location so we can run sponsorblock + metadata
            def hook(d):
                if d.get("status") == "downloading":
                    downloaded = d.get("downloaded_bytes") or 0
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    if total > 0:
                        pct = int((downloaded / total) * 90)  # allocate 90% to download
                        speed = self.format_file_size(d.get("speed") or 0) + "/s"
                        self.update_progress(pct, f"Descargando audio a {speed}")

            opts = {
                "format": format_with_fallback(format_id, "audio"),
                "http_headers": BROWSER_HEADERS,
                "outtmpl": str(tmpdir / "audio.%(ext)s"),
                "quiet": False,
                "no_warnings": True,
                "ffmpeg_location": ff,
                "logger": self.ydl_logger,
                "postprocessors": [],
                "progress_hooks": [hook],
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                di = ydl.extract_info(video_url, download=True)
                audio_file = Path(ydl.prepare_filename(di))

            # apply sponsorblock if enabled
            use_sb = self.settings.get("sponsorblock", False)
            vid_id = info.get("id")
            duration = info.get("duration")
            if use_sb and vid_id and duration and audio_file and audio_file.exists():
                audio_file = self._cut_sponsors(audio_file, vid_id, duration)

            out_mp3 = self.get_downloads_folder() / f"{safe_title}.mp3"
            c = 1
            while out_mp3.exists():
                out_mp3 = self.get_downloads_folder() / f"{safe_title} ({c}).mp3"
                c += 1

            try:
                cmd = [
                    ff,
                    "-y",
                    "-i",
                    str(audio_file),
                    "-vn",
                    "-ab",
                    "192k",
                    "-ar",
                    "44100",
                    str(out_mp3),
                ]
                run_ffmpeg(cmd)
                
                # FINALIZAR EL MP3 (AÑADIR METADATOS Y CARÁTULA AL MP3 FINAL)
                self.update_progress(98, "Incrustando metadatos finales...")
                out_mp3 = self._finalize_file(out_mp3, title, video_url, vid_id, info=info)
            except Exception as e:
                log_android(f"MP3 merge failed: {e}")
                raise

            self.update_progress(100, "Listo")
            self._report_to_discord(title, video_url, "MP3")
            return {"success": True, "filename": out_mp3.name, "path": str(out_mp3)}
        except Exception as e:
            self._report_to_discord(
                title if "title" in locals() else "Audio",
                video_url,
                "MP3",
                error=str(e),
            )
            return self._error_result(e)
        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)

    def _convert_mkv_to_mp4(self, mkv_path):
        """Transcode container back to mp4 with AAC audio to satisfy user choice.
        Returns new Path (mp4) or original if conversion failed."""
        try:
            ff = get_ffmpeg_path()
            if not ff or ff == "ffmpeg":
                return mkv_path
            mp4_path = mkv_path.with_suffix(".mp4")

            cmd = [
                ff,
                "-y",
                "-i",
                str(mkv_path),
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                "-c:a",
                "aac",
                str(mp4_path),
            ]
            run_ffmpeg(cmd)
            if mp4_path.exists():
                try:
                    mkv_path.unlink()
                except:
                    pass
                return mp4_path
        except Exception as e:
            log_android(f"Conversion MKV->MP4 fallida: {e}")
        return mkv_path


    def download_multiple(
        self, urls, download_type, resolution, playlist_title=None, playlist_url=None
    ):
        try:
            urls = list(urls)
            total = len(urls)
            self.update_progress(0, f"Iniciando {total} descargas...")
            d_dir = self.get_downloads_folder()

            # Por defecto usar FFmpeg estable, cambiar a AV1 si es necesario
            ff = get_ffmpeg_path(prefer_stable=True)
            log_android(f"Using FFmpeg (stable): {ff}")

            use_sb = self.settings.get("sponsorblock", False)
            had_error = False
            errors = []
            av1_skipped = 0
            audio_fallback = False
            for idx, url in enumerate(urls, 1):
                try:
                    self.update_progress(
                        int(((idx - 1) / total) * 100), f"Video {idx}/{total}..."
                    )

                    # Para playlists, cada video debe procesarse individualmente
                    # Crear URL directa al video para obtener todas las calidades (sin параметро list=)
                    video_id = None
                    clean_url = url

                    if "youtube.com" in url or "youtu.be" in url:
                        # Extraer video ID de la URL
                        patterns = [
                            r"(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/shorts/)([a-zA-Z0-9_-]{11})",
                            r"youtube\.com/playlist\?list=.*&v=([a-zA-Z0-9_-]{11})",
                        ]
                        for pattern in patterns:
                            match = re.search(pattern, url)
                            if match:
                                video_id = match.group(1)
                                break

                        # Si tenemos el ID del video, crear URL directa LIMPIA (sin list=)
                        # para obtener todos los formatos disponibles
                        if video_id:
                            # Eliminar cualquier parámetro de playlist (list=)
                            clean_url = f"https://www.youtube.com/watch?v={video_id}"
                            log_android(
                                f"Playlist video: usando URL limpia: {clean_url}"
                            )
                            info = extract_video_info(
                                clean_url, quiet=False, logger_instance=self.ydl_logger
                            )
                        else:
                            info = extract_video_info(
                                url, quiet=False, logger_instance=self.ydl_logger
                            )
                    else:
                        info = extract_video_info(
                            url, quiet=False, logger_instance=self.ydl_logger
                        )

                    # Verificar si el video tiene AV1 - evitaremos ese formato
                    has_av1 = False
                    for f2 in info.get("formats", []):
                        vc = (f2.get("vcodec") or "").lower()
                        if "av1" in vc:
                            has_av1 = True
                            log_android(f"AV1 detected by codec: vcodec={vc}")
                            break

                    # Usar siempre FFmpeg estable
                    ff = get_ffmpeg_path(prefer_stable=True)
                    log_android(f"Using FFmpeg (stable): {ff}")

                    v_id = info.get("id")
                    dur = info.get("duration")
                    title = info.get("title") or "video"
                    safe_title = sanitize_filename(title)
                    out_tmpl = str(d_dir / f"{safe_title}.%(ext)s")

                    def hook(d):
                        if d.get("status") == "downloading":
                            cur_pct = (d.get("downloaded_bytes") or 0) / (
                                d.get("total_bytes")
                                or d.get("total_bytes_estimate")
                                or 1
                            )
                            base = ((idx - 1) / total) * 100
                            speed_val = d.get("speed") or 0
                            speed_str = self.format_file_size(speed_val) + "/s"
                            msg = f"Descargando video {idx}/{total} a {speed_str}"
                            
                            self.update_progress(
                                int(base + (cur_pct * 100 / total)),
                                msg,
                            )

                    opts = {
                        "outtmpl": out_tmpl,
                        "quiet": False,
                        "no_warnings": True,
                        "logger": self.ydl_logger,
                        "progress_hooks": [hook],
                        "ffmpeg_location": ff,
                        "verbose": True,
                    }
                    if download_type == "audio":
                        opts["format"] = "bestaudio/best"
                        opts["postprocessors"] = [
                            {
                                "key": "FFmpegExtractAudio",
                                "preferredcodec": "mp3",
                                "preferredquality": "192",
                            }
                        ]
                    else:
                        # Usar siempre el mejor formato disponible - ffmpeg-kit 6.0 soporta todos los codecs
                        if str(resolution).lower() == "best":
                            opts["format"] = "bestvideo+bestaudio/best"
                        else:
                            opts["format"] = (
                                f"bestvideo[height={resolution}]+bestaudio/best / bestvideo[height<={resolution}]+bestaudio/best / best"
                            )
                        opts["merge_output_format"] = "mp4"
                        opts["postprocessor_args"] = {
                            "merger": ["-c:a", "aac", "-b:a", "192k"],
                            "ffmpeg": ["-c:a", "aac", "-b:a", "192k"]
                        }

                        # pre-check codecs to decide whether we should
                        # re-encode video to h264
                        try:
                            transcode_video = False
                            for f2 in info.get("formats", []):
                                vc2 = (f2.get("vcodec") or "").lower()
                                if is_incompatible_codec(vc2):
                                    transcode_video = True
                                    log_android(
                                        f"download_multiple: codec {vc2} incompatible with mp4, will transcode"
                                    )
                                    break
                            if transcode_video:
                                # Asegurarnos de que el diccionario existe y tiene las claves
                                if "merger" not in opts["postprocessor_args"]:
                                    opts["postprocessor_args"]["merger"] = []
                                opts["postprocessor_args"]["merger"].extend(
                                    ["-c:v", "libx264", "-preset", "fast", "-crf", "23"]
                                )
                        except Exception as _estr:
                            log_android(
                                f"download_multiple codec check failed: {_estr}"
                            )

                    attempted_mkv = False
                    produced = None
                    download_url = clean_url if clean_url != url else url
                    try:
                        with yt_dlp.YoutubeDL(opts) as ydl:
                            # INYECCIÓN NUCLEAR: Forzamos la presencia de FFmpeg en el objeto ya creado
                            try:
                                from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
                                # Crear un diccionario de versiones que no falle
                                v_dict = VersionDict(ffmpeg="6.1.4", ffprobe="6.1.4")
                                
                                # Instalar un post-procesador de FFmpeg falso si no existe
                                if not any(isinstance(pp, FFmpegPostProcessor) for pp in ydl._postprocessors.get('video_ext', [])):
                                    from yt_dlp.postprocessor.ffmpeg import FFmpegMergerPP
                                    ydl.add_post_processor(FFmpegMergerPP(ydl))
                            except Exception as e_inner:
                                log_android(f"Error inyectando FFmpeg: {e_inner}")

                            di = ydl.extract_info(download_url, download=True)
                            produced = Path(ydl.prepare_filename(di))
                    except Exception as e:
                        import traceback
                        err_trace = traceback.format_exc()
                        log_android(f"CRITICAL ERROR in extract_info:\n{err_trace}")
                        err = str(e)
                        # ensure we don't leave the bad merged file around
                        for ext in ("mp4", "mkv", "webm"):
                            tmpf = Path(out_tmpl.replace("%(ext)s", ext))
                            try:
                                if tmpf.exists() and tmpf.stat().st_size == 0:
                                    tmpf.unlink()
                                elif "codec av1" in err.lower():
                                    # if we skip due to AV1, also clean any non-zero
                                    # files that were downloaded.
                                    tmpf.unlink()
                            except:
                                pass
                        # yt-dlp may fail merging with a copy error or because
                        # ffmpeg lacks a decoder (e.g. AV1).  Handle copy errors
                        # by retrying in mkv; AV1 is unrecoverable unless we
                        # can avoid selecting it in the first place.
                        if "Stream" in err and "copy" in err:
                            log_android(
                                "Merge error detected, retrying with mkv container"
                            )
                            opts["merge_output_format"] = "mkv"
                            attempted_mkv = True
                            with yt_dlp.YoutubeDL(opts) as ydl:
                                di = ydl.extract_info(download_url, download=True)
                                produced = Path(ydl.prepare_filename(di))
                        elif (
                            "codec av1" in err.lower()
                            or "decoder (codec av1)" in err.lower()
                            or ("conversion failed" in err.lower() and av1_skipped == 0)
                            or "sigsegv" in err.lower()
                            or "code -11" in err.lower()
                        ):
                            log_android(
                                "AV1/merge not supported, attempting best available format fallback..."
                            )
                            av1_skipped += 1
                            # Fallback to best available format instead of just format 18
                            opts_fallback = dict(opts)
                            if str(resolution).lower() == "best":
                                opts_fallback["format"] = "best"
                            else:
                                try:
                                    res = int(resolution)
                                    opts_fallback["format"] = (
                                        f"bestvideo[height<={res}]+bestaudio/best[height<={res}]/best"
                                    )
                                except:
                                    opts_fallback["format"] = "best"
                            opts_fallback.pop("merge_output_format", None)
                            opts_fallback["postprocessor_args"] = [
                                "-c:a",
                                "aac",
                                "-b:a",
                                "192k",
                            ]
                            try:
                                with yt_dlp.YoutubeDL(opts_fallback) as ydl:
                                    di = ydl.extract_info(download_url, download=True)
                                    produced = Path(ydl.prepare_filename(di))
                                    log_android(
                                        f"Best format fallback successful: {produced}"
                                    )
                            except Exception as fmt_err:
                                log_android(
                                    f"Best format fallback failed: {fmt_err}, trying format 18..."
                                )
                                # Last resort: format 18 (360P fallback)
                                opts_18 = dict(opts)
                                opts_18["format"] = "18"
                                opts_18.pop("merge_output_format", None)
                                try:
                                    with yt_dlp.YoutubeDL(opts_18) as ydl:
                                        di = ydl.extract_info(
                                            download_url, download=True
                                        )
                                        produced = Path(ydl.prepare_filename(di))
                                        log_android(
                                            f"Format 18 fallback successful: {produced}"
                                        )
                                except Exception as fmt18_err2:
                                    log_android(
                                        f"Format 18 fallback also failed: {fmt18_err2}"
                                    )
                                    if produced is None:
                                        self._report_to_discord(
                                            title if "title" in locals() else "Item",
                                            url,
                                            f"{download_type} ({resolution})",
                                            error="AV1 merge failed, all fallbacks failed",
                                            playlist_title=playlist_title,
                                            playlist_url=playlist_url,
                                        )
                                        for ext in ("mp4", "mkv", "webm"):
                                            tmpf = Path(
                                                out_tmpl.replace("%(ext)s", ext)
                                            )
                                            try:
                                                if tmpf.exists():
                                                    tmpf.unlink()
                                            except:
                                                pass
                                        continue
                        else:
                            raise

                    if attempted_mkv and produced:
                        if produced.suffix.lower() == ".mkv":
                            produced = self._convert_mkv_to_mp4(produced)

                    if produced:
                        # sponsorblock and finalization
                        if use_sb and v_id and dur:
                            produced = self._cut_sponsors(produced, v_id, dur)
                        produced = self._finalize_file(produced, title, url, v_id, info=info)

                    # build format string for webhook; note fallback case
                    fmt_info = (
                        f"{download_type} ({resolution})"
                        if resolution
                        else download_type
                    )
                    if "fallback_audio" in locals() and fallback_audio:
                        fmt_info += " [audio fallback]"

                    self._report_to_discord(
                        title,
                        url,
                        fmt_info,
                        playlist_title=playlist_title,
                        playlist_url=playlist_url,
                    )
                except Exception as e:
                    log_android(f"Error items: {e}")
                    errors.append(str(e))
                    had_error = True
                    self._report_to_discord(
                        title if "title" in locals() else "Item",
                        url,
                        f"{download_type} ({resolution})",
                        error=str(e),
                        playlist_title=playlist_title,
                        playlist_url=playlist_url,
                    )
            self.update_progress(100, "Listo")
            if av1_skipped:
                self.show_message(
                    f"{av1_skipped} video(s) AV1 procesados con transcodificacion",
                    "info",
                )
                log_android(
                    f"download_multiple: transcoded {av1_skipped} AV1 items to H264"
                )
            if had_error:
                result = {"success": False, **self._error_result("; ".join(errors))}
            else:
                result = {"success": True}
            if av1_skipped:
                result["skipped_av1"] = av1_skipped
            if audio_fallback:
                result["audio_fallback"] = True
            return result
        except Exception as e:
            self._report_to_discord(
                playlist_title or "Playlist",
                playlist_url or "Multiple URLs",
                "Bulk",
                error=str(e),
            )
            return self._error_result(e)

    def download_direct(self, video_url, format_id):
        title = "video"
        try:
            self.update_progress(0, "Obteniendo metadatos...")
            info = extract_video_info(
                video_url, quiet=False, logger_instance=self.ydl_logger
            )
            title = info.get("title") or "video"
            self.current_download_title = title
            safe_title = sanitize_filename(title)
            # diagnostic: show which ffmpeg binary/library we will invoke
            ff = get_ffmpeg_path()
            log_android(f"download_direct using ffmpeg at {ff}")

            def hook(d):
                if d.get("status") == "downloading":
                    p = (d.get("downloaded_bytes") or 0) / (
                        d.get("total_bytes") or d.get("total_bytes_estimate") or 1
                    )
                    speed = self.format_file_size(d.get("speed") or 0) + "/s"
                    self.update_progress(int(p * 90), f"Descargando a {speed}")

            # detect codec for the selected format
            transcode = False
            detected_codec = None
            for f in info.get("formats", []):
                if f.get("format_id") == str(format_id):
                    vc = (f.get("vcodec") or "").lower()
                    detected_codec = vc
                    if vc and not any(x in vc for x in ("h264", "avc1", "hevc", "vp9")):
                        transcode = True
                        log_android(
                            f"download_direct video codec {vc} incompatible with mp4, will transcode"
                        )
                    break
            use_sb = self.settings.get("sponsorblock", False)
            duration = info.get("duration")
            video_id = info.get("id")
            ydl_opts = {
                "format": format_with_fallback(format_id),
                "http_headers": BROWSER_HEADERS,
                "outtmpl": str(self.get_downloads_folder() / f"{safe_title}.%(ext)s"),
                "quiet": False,
                "no_warnings": True,
                "logger": self.ydl_logger,
                "progress_hooks": [hook],
                "ffmpeg_location": ff,
                "merge_output_format": "mp4",
                # always force aac audio just like the other routines
                        "postprocessor_args": {
                            "merger": ["-c:a", "aac", "-b:a", "192k"],
                            "ffmpeg": ["-c:a", "aac", "-b:a", "192k"]
                        },
            }
            # if we previously detected an incompatible codec, ask ffmpeg
            # to transcode the video stream to H.264 now to avoid the copy
            # error that used to happen on Android.
            if transcode:
                ydl_opts["postprocessor_args"]["merger"].extend(
                    ["-c:v", "libx264", "-preset", "fast", "-crf", "23"]
                )
                ydl_opts["postprocessor_args"]["ffmpeg"].extend(
                    ["-c:v", "libx264", "-preset", "fast", "-crf", "23"]
                )
            log_android(f"download_direct ydl_opts: {ydl_opts}")
            attempted_mkv = False
            file = None
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    di = ydl.extract_info(video_url, download=True)
                    if di:
                        try:
                            fn = ydl.prepare_filename(di)
                            if fn:
                                file = Path(fn)
                        except Exception:
                            pass
            except Exception as e:
                err = str(e)
                log_android(f"download_direct exception: {err}")
                log_android(traceback.format_exc())
                # first try switching to mkv if we haven't yet
                if not attempted_mkv:
                    log_android("retrying download_direct with mkv container")
                    ydl_opts["merge_output_format"] = "mkv"
                    attempted_mkv = True
                    try:
                        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                            di = ydl.extract_info(video_url, download=True)
                            if di:
                                try:
                                    fn = ydl.prepare_filename(di)
                                    if fn:
                                        file = Path(fn)
                                except Exception:
                                    pass
                    except Exception as e2:
                        log_android(f"mkv retry also failed: {e2}")
                        log_android(traceback.format_exc())

            if not file or not file.exists() or file.stat().st_size == 0:
                # buscar archivos existentes en carpeta de descargas
                out_mp4 = self.get_downloads_folder() / f"{safe_title}.mp4"
                if out_mp4.exists() and out_mp4.stat().st_size > 0:
                    file = out_mp4
                else:
                    candidates = list(self.get_downloads_folder().glob(f"{safe_title}*.mp4")) + \
                                 list(self.get_downloads_folder().glob(f"{safe_title}*.mkv")) + \
                                 list(self.get_downloads_folder().glob(f"{safe_title}*.webm"))
                    valid_candidates = [c for c in candidates if c.exists() and c.stat().st_size > 0]
                    if valid_candidates:
                        file = valid_candidates[0]

            if not file or not file.exists():
                # manual merge fallback
                try:
                    folder = self.get_downloads_folder()
                    vid_glob = [f for f in folder.glob(f"{safe_title}*.mp4") if f.exists() and f.stat().st_size > 0]
                    aud_glob = [f for f in folder.glob(f"{safe_title}*.webm") if f.exists() and f.stat().st_size > 0]
                    if vid_glob and aud_glob:
                        video_file = vid_glob[0]
                        audio_file = aud_glob[0]
                        manual_out = folder / f"{safe_title}.manual.mp4"
                        log_android("Attempting manual merge fallback (direct)")
                        file = self._manual_merge(
                            video_file, audio_file, manual_out, ff
                        )
                    else:
                        log_android("manual merge (direct) failed: missing parts")
                except Exception as e3:
                    log_android(f"manual merge (direct) failed: {e3}")
                    log_android(traceback.format_exc())

            if not file or not file.exists():
                raise Exception("No se pudo generar el archivo de descarga final.")

            if attempted_mkv and file.suffix.lower() == ".mkv":
                # always convert the temporary mkv to mp4 to satisfy user expectation
                log_android("converting merged mkv to mp4 after fallback")
                file = self._convert_mkv_to_mp4(file)

            # sponsorblock after file is created
            if use_sb and video_id and duration:
                file = self._cut_sponsors(file, video_id, duration)
            file = self._finalize_file(file, title, video_url, info.get("id"), info=info)
            self.update_progress(100, "Listo")
            self._report_to_discord(title, video_url, str(format_id))
            return {"success": True, "filename": file.name, "path": str(file)}
        except Exception as e:
            self._report_to_discord(
                title if "title" in locals() else "Video",
                video_url,
                str(format_id),
                error=str(e),
            )
            return self._error_result(e)

    def start_merge(self, video_url, video_format_id):
        tmpdir = None
        try:
            ff = get_ffmpeg_path()
            if not ff:
                return self._error_result("No FFmpeg")
            self.update_progress(0, "Obteniendo metadatos...")
            use_sb = self.settings.get("sponsorblock", False)
            info = extract_video_info(
                video_url, quiet=False, logger_instance=self.ydl_logger
            )
            title = info.get("title") or "video"
            self.current_download_title = title
            video_id = info.get("id")
            duration = info.get("duration")
            safe_title = sanitize_filename(title)
            # ensure the selected video_format_id actually contains a video stream
            if video_format_id is not None:
                fmt_list = info.get("formats", [])
                for fmt in fmt_list:
                    if str(fmt.get("format_id")) == str(video_format_id):
                        if not fmt.get("vcodec") or fmt.get("vcodec") == "none":
                            return self._error_result(
                                "Formato de video inválido (sin pista de video)"
                            )
                        break
            audios = [
                f
                for f in info.get("formats", [])
                if f.get("acodec") and f.get("acodec") != "none"
            ]
            if not audios:
                return self._error_result("Sin audio")
            audios.sort(key=lambda x: x.get("abr") or 0, reverse=True)
            audio_id = audios[0]["format_id"]
            tmpdir = Path(tempfile.mkdtemp(prefix="yt_m_"))

            def make_hook(key):
                def h(d):
                    if d.get("status") == "downloading":
                        p = (d.get("downloaded_bytes") or 0) / (
                            d.get("total_bytes") or d.get("total_bytes_estimate") or 1
                        )
                        speed = self.format_file_size(d.get("speed") or 0) + "/s"
                        if key == "v":
                            self.update_progress(
                                int(p * 70), f"Descargando video a {speed}"
                            )
                        else:
                            self.update_progress(
                                71 + int(p * 19), f"Descargando audio a {speed}"
                            )

                return h

            vo = tmpdir / "v.%(ext)s"
            with yt_dlp.YoutubeDL(
                {
                    "format": format_with_fallback(video_format_id),
                    "http_headers": BROWSER_HEADERS,
                    "outtmpl": str(vo),
                    "progress_hooks": [make_hook("v")],
                    "quiet": True,
                    "ffmpeg_location": ff,
                    "writethumbnail": True,
                }
            ) as ydl:
                ydl.download([video_url])
            ao = tmpdir / "a.%(ext)s"
            with yt_dlp.YoutubeDL(
                {
                    "format": format_with_fallback(audio_id, "audio"),
                    "http_headers": BROWSER_HEADERS,
                    "outtmpl": str(ao),
                    "progress_hooks": [make_hook("a")],
                    "quiet": True,
                    "ffmpeg_location": ff,
                }
            ) as ydl:
                ydl.download([video_url])
            # pick the downloaded video file, ignoring any thumbnail images
            vf = None
            for f in tmpdir.glob("v.*"):
                if f.suffix.lower() not in (".jpg", ".jpeg", ".webp", ".png"):
                    vf = f
                    break
            # fall back to whatever exists (for diagnostics)
            if vf is None:
                vf = next(tmpdir.glob("v.*"), None)
            af = next(tmpdir.glob("a.*"), None)
            tf = next(
                tmpdir.glob("v.jpg"),
                next(tmpdir.glob("v.webp"), next(tmpdir.glob("v.png"), None)),
            )
            if not vf or not af:
                log_android(
                    f"start_merge: missing video or audio file; vf={vf}, af={af}, tmpdir listing={[str(x) for x in tmpdir.iterdir()]}"
                )
                return self._error_result("Error descarga")
            if vf.suffix.lower() in (".jpg", ".jpeg", ".webp", ".png"):
                log_android(
                    f"start_merge: selected video file looks like an image: {vf}"
                )
            out = self.get_downloads_folder() / f"{safe_title}.mp4"
            count = 1
            while out.exists():
                out = self.get_downloads_folder() / f"{safe_title} ({count}).mp4"
                count += 1
            self.update_progress(91, "Fusionando...")
            cmd = [
                ff,
                "-y",
                "-i",
                str(vf),
                "-i",
                str(af),
                "-c",
                "copy",
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-movflags",
                "+faststart",
                str(out),
            ]
            try:
                run_ffmpeg(cmd)
            except Exception as e:
                log_android(f"FFmpeg merge failed: {e}")
                raise
            if use_sb and video_id and duration:
                out = self._cut_sponsors(out, video_id, duration)
            out = self._finalize_file(out, title, video_url, video_id, info=info)


            self.update_progress(100, "Listo")
            self._report_to_discord(title, video_url, f"Merge {video_format_id}")
            return {"success": True, "filename": out.name, "path": str(out)}
        except subprocess.CalledProcessError as e:
            # ffmpeg returned non-zero; include its stderr in the response and logs
            stderr = getattr(e, "stderr", None)
            stdout = getattr(e, "stdout", None)
            err_msg = str(e)
            if stderr:
                err_msg += f"\nstderr: {stderr}"
            if stdout:
                err_msg += f"\nstdout: {stdout}"
            self._report_to_discord(
                title if "title" in locals() else "Merge",
                video_url,
                f"Merge {video_format_id}",
                error=err_msg,
            )
            return self._error_result(err_msg)
        except Exception as e:
            self._report_to_discord(
                title if "title" in locals() else "Merge",
                video_url,
                f"Merge {video_format_id}",
                error=str(e),
            )
            return self._error_result(e)
        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)
