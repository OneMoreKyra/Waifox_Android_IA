import sys
import os
from pathlib import Path
import json
import uuid
import time
import logging
import urllib.request
import urllib.parse
import hashlib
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
CURRENT_VERSION = "3.0.2"
# Endpoint del Worker intermediario (ver worker/). Sin secretos en la app:
# el webhook de Discord vive solo como secreto del Worker.
REPORT_ENDPOINT = "https://waifox-reports.sunna-140.workers.dev/report"
PING_ENDPOINT = "https://waifox-reports.sunna-140.workers.dev/ping"
ANNOUNCEMENTS_ENDPOINT = "https://waifox-reports.sunna-140.workers.dev/announcements"

logger = logging.getLogger(__name__)

def _redact_log_text(msg):
    """Item 3: nunca URLs ni titulos/rutas de descarga en logcat."""
    text = str(msg)
    text = re.sub(r"https?://\S+", "<url>", text)
    text = re.sub(r"(Destination:\s*).*", r"\1<archivo>", text)
    text = re.sub(r"title=[^'\"]*", "title=<titulo>", text)
    text = re.sub(r"/(?:storage|data|sdcard)/\S+", "<ruta>", text)
    return text


def _version_tuple(v):
    """Tupla numerica comparable (2.2.10 > 2.2.2); ignora sufijos no numericos."""
    parts = [int(x) for x in re.findall(r"\d+", str(v or ""))[:4]]
    return tuple(parts + [0] * (4 - len(parts)))


def _atomic_replace_file(src, dst):
    """Item 14: copia a temporal junto al destino y renombra atomico.
    El original solo desaparece cuando el reemplazo ya esta en su sitio."""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{dst.name}.tmp-{uuid.uuid4().hex[:8]}"
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
    try:
        src.unlink()
    except Exception:
        pass
    return dst


def _safe_extract_zip(zf, dest):
    """Item 1: extraccion anti Zip-Slip, sin symlinks y con limites de tamano."""
    dest = Path(dest).resolve()
    total = 0
    for info in zf.infolist():
        name = info.filename
        if not name or name.endswith("/"):
            continue
        # Symlink unix dentro del zip: rechazar.
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            raise Exception(f"Entrada symlink no permitida en el paquete: {name}")
        target = (dest / name).resolve()
        if dest != target and dest not in target.parents:
            raise Exception(f"Ruta fuera de destino en el paquete: {name}")
        total += info.file_size
        if total > 100 * 1024 * 1024:
            raise Exception("Paquete demasiado grande al extraer.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info) as src_f, open(target, "wb") as out_f:
            shutil.copyfileobj(src_f, out_f)


def log_android(msg):
    msg = _redact_log_text(msg)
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
                log_android(f"FFmpeg Bridge (Popen interceptado): {len(cmd)} args")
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
        log_android(f"FFmpeg Bridge (Manual): Ejecutando ({len(cmd_str_list)} args)")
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

INCOMPATIBLE_CODECS = ["av1", "av1x"]
FALLBACK_CODEC = "libx264"


def is_incompatible_codec(codec_str):
    if not codec_str or not isinstance(codec_str, str):
        return False
    codec_lower = codec_str.lower()
    return any(inc in codec_lower for inc in INCOMPATIBLE_CODECS)


def get_ffmpeg_path():
    global _cached_ffmpeg
    if _cached_ffmpeg is not None:
        return _cached_ffmpeg
    # Para el puente de software, indicamos una ruta que 'exista' en Android
    # pero que sea inofensiva. El parche se encargara del resto.
    bridge_path = "/system/bin/true"
    if os.path.exists(bridge_path):
        _cached_ffmpeg = bridge_path
        return bridge_path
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
        "socket_timeout": 20,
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


# Item 7: cache corta de info ya extraida (buscar -> descargar no re-extrae).
_info_cache = {}
_INFO_CACHE_TTL = 300  # 5 min; las URLs de formato caducan, no alargar


def extract_video_info(video_url, quiet=True, logger_instance=None):
    """Info de un video o playlist.

    Item 7: estrategias SECUENCIALES (antes 5 en paralelo siempre, lo que
    multiplicaba peticiones y facilitaba el bloqueo anti-bot). La primera
    que devuelve playlist o >=10 formatos gana; las demas solo corren si la
    anterior falla o trae pocos formatos. Timeout por estrategia (45 s) y
    global (150 s): un hilo colgado no bloquea al resto (se abandona).
    """
    video_url = normalize_video_url(video_url)
    force_playlist = bool(re.search(r"[?&]list=", video_url))

    if not force_playlist:
        cached = _info_cache.get(video_url)
        if cached and time.time() - cached[0] < _INFO_CACHE_TTL:
            return cached[1]

    is_youtube = "youtube.com" in video_url or "youtu.be" in video_url
    if not is_youtube:
        # No-YouTube: una sola estrategia, no disparar anti-bot (429).
        client_names = [None]
    else:
        client_names = [None, "mweb", "web_creator", "web", "android"]
    strategies = [
        (name or "default",
         get_ydl_opts(quiet=True, player_client=name, logger_instance=logger_instance))
        for name in client_names
    ]
    if force_playlist:
        for _name, opts in strategies:
            opts["yes_playlist"] = True
            opts["grabber"] = True

    def _try_strategy(name, opts):
        try:
            log_android(f"Intentando estrategia: {name}")
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(video_url, download=False), None
        except Exception as e:
            return None, str(e)

    from concurrent.futures import ThreadPoolExecutor

    last_error = None
    best_info = None
    deadline = time.time() + 150
    if logger_instance and hasattr(logger_instance, "silent"):
        logger_instance.silent = True
    try:
        for name, opts in strategies:
            remaining = deadline - time.time()
            if remaining <= 0:
                last_error = last_error or "timeout global de extraccion"
                break
            executor = ThreadPoolExecutor(max_workers=1)
            future = executor.submit(_try_strategy, name, opts)
            try:
                info, err = future.result(timeout=min(45, remaining))
            except Exception as e:
                info = None
                err = f"timeout estrategia {name}" if not future.done() else str(e)
            finally:
                try:
                    executor.shutdown(wait=False, cancel_futures=True)
                except TypeError:  # Python < 3.9
                    executor.shutdown(wait=False)

            if err:
                last_error = err
                log_android(f"Estrategia {name} fallo: {err[:100]}")
                continue
            if not info:
                continue
            if info.get("_type") == "playlist" or "entries" in info:
                log_android(
                    f"Estrategia {name} devolvio playlist con {len(info.get('entries', []))} entradas"
                )
                return info
            if force_playlist:
                log_android(f"Estrategia {name} devolvio video en vez de playlist, ignorando")
                continue
            fmts = info.get("formats") or []
            # android suele traer ~5 formatos; web completo >15. Exigimos 10
            # para darla por buena; si no, guardamos la mejor y probamos otra.
            if len(fmts) >= 10 or len(strategies) == 1:
                log_android(f"Estrategia {name} exitosa con {len(fmts)} formatos")
                _info_cache[video_url] = (time.time(), info)
                return info
            log_android(f"Estrategia {name} formatos limitados ({len(fmts)}), probando otra...")
            if best_info is None or len(fmts) > len(best_info.get("formats") or []):
                best_info = info
    finally:
        if logger_instance and hasattr(logger_instance, "silent"):
            logger_instance.silent = False

    if best_info:
        log_android("Ninguna estrategia devolvio multiples formatos, usando la mejor limitada")
        _info_cache[video_url] = (time.time(), best_info)
        return best_info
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
        self._settings_lock = threading.RLock()
        self.settings = self.load_settings()
        self.ydl_logger = YdlLogger(self)
        self._last_progress_at = 0.0
        # Item 22: anuncios + auto-actualizacion yt-dlp (solo si el flag esta
        # activo), en segundo plano y con retraso para que la UI ya exista.
        for delay, fn in ((12, self._check_announcements_bg),
                          (20, self._maybe_auto_update_ytdlp_bg)):
            timer = threading.Timer(delay, fn)
            timer.daemon = True
            timer.start()

    def load_settings(self):
        default_settings = {
            "download_folder": str(self.default_downloads),
            "theme": "dark",
            "sponsorblock": False,
            "autoClipboard": False,
            "compatToggle": True,
            "backgroundDownloads": True,
            # Item 22: flag de auto-actualizacion de yt-dlp en segundo plano.
            "ytdlpAutoUpdate": False,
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
            except Exception as e:
                # No perder el JSON corrupto en silencio: queda como respaldo.
                log_android(f"settings.json ilegible ({e}), usando valores por defecto")
                try:
                    os.replace(self.settings_file,
                               Path(str(self.settings_file) + ".corrupt"))
                except Exception:
                    pass
        return default_settings

    def save_settings(self):
        """Item 15: escritura atomica (temporal + fsync + rename) con lock;
        varios hilos ya no pueden dejar el JSON a medias."""
        with self._settings_lock:
            tmp = Path(str(self.settings_file) + ".tmp")
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.settings, f, indent=4)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.settings_file)
            except Exception as e:
                log_android(f"No se pudieron guardar los ajustes: {e}")
                try:
                    if tmp.exists():
                        tmp.unlink()
                except Exception:
                    pass

    def get_settings(self):
        with self._settings_lock:
            return dict(self.settings)

    def select_download_folder(self):
        # Item 21: la carpeta real la elige Java (ACTION_OPEN_DOCUMENT_TREE
        # intercepta esta llamada en executeAsync); este metodo solo queda
        # como respaldo del puente sincrono, no borrar sin tocar Java.
        return {"success": True, "path": str(self.default_downloads)}

    def save_download_folder(self, new_dir):
        with self._settings_lock:
            self.settings["download_folder"] = str(new_dir)
            self.save_settings()
        return {"success": True}

    def get_downloads_folder(self):
        folder = Path(self.settings.get("download_folder", str(self.default_downloads)))
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def save_theme(self, theme):
        with self._settings_lock:
            self.settings["theme"] = str(theme)
            self.save_settings()
        return {"success": True}

    def save_sponsorblock(self, enabled):
        with self._settings_lock:
            self.settings["sponsorblock"] = bool(enabled)
            self.save_settings()
        return {"success": True}

    def save_autoClipboard(self, enabled):
        with self._settings_lock:
            self.settings["autoClipboard"] = bool(enabled)
            self.save_settings()
        return {"success": True}

    def save_compatToggle(self, enabled):
        with self._settings_lock:
            self.settings["compatToggle"] = bool(enabled)
            self.save_settings()
        return {"success": True}

    def save_backgroundDownloads(self, enabled):
        with self._settings_lock:
            self.settings["backgroundDownloads"] = bool(enabled)
            self.save_settings()
        return {"success": True}

    def save_ytdlpAutoUpdate(self, enabled):
        """Item 22: flag UI 'Actualizar yt-dlp automaticamente' (def. apagado).
        Requiere alta en la allowlist de Java y toggle en la UI."""
        with self._settings_lock:
            self.settings["ytdlpAutoUpdate"] = bool(enabled)
            self.save_settings()
        return {"success": True}

    # --- Item 22: anuncios del Worker ---
    def get_announcements(self):
        """Consume GET /announcements del Worker. Requiere alta en la
        allowlist de Java si la UI lo llama; el aviso de arranque no."""
        try:
            req = urllib.request.Request(
                ANNOUNCEMENTS_ENDPOINT, headers={"User-Agent": "WaiFox-Android"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read(65536).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("respuesta no valida")
            message = re.sub(r"<[^>]*>", "", str(data.get("message") or "")).strip()[:500]
            min_version = str(data.get("min_version") or "").strip() or None
            return {
                "success": True,
                "message": message,
                "min_version": min_version,
                "updated_at": data.get("updated_at"),
                "update_required": bool(
                    min_version
                    and _version_tuple(min_version) > _version_tuple(CURRENT_VERSION)),
            }
        except Exception as e:
            log_android(f"Anuncios no disponibles: {e}")
            return {"success": False, "message": "", "min_version": None,
                    "update_required": False}

    def _check_announcements_bg(self):
        try:
            res = self.get_announcements()
            if res.get("message"):
                self.show_message(res["message"], "info")
            elif res.get("update_required"):
                self.show_message(
                    f"Esta version ya no es compatible; actualiza a la "
                    f"{res['min_version']} o superior.", "info")
        except Exception as e:
            log_android(f"Error revisando anuncios: {e}")

    # --- Item 22: auto-actualizacion yt-dlp en segundo plano ---
    def _maybe_auto_update_ytdlp_bg(self):
        try:
            if not self.settings.get("ytdlpAutoUpdate", False):
                return
            # No tocar yt-dlp mientras una descarga esta en curso: el
            # progreso reciente lo delata; reintentar hasta ~10 min.
            for _ in range(20):
                if time.time() - getattr(self, "_last_progress_at", 0.0) > 90:
                    break
                time.sleep(30)
            else:
                log_android("Auto-actualizacion yt-dlp pospuesta: descarga en curso")
                return
            res = self.check_ytdlp_update()
            if res and res.get("has_update"):
                upd = self.update_ytdlp()
                if upd.get("success"):
                    self.show_message(
                        f"yt-dlp actualizado a v{upd.get('new_version')}", "info")
                else:
                    log_android(f"Auto-actualizacion yt-dlp fallo: {upd.get('error')}")
        except Exception as e:
            log_android(f"Error en auto-actualizacion yt-dlp: {e}")

    # --- Item 22: espacio libre antes de descargar ---
    def _estimate_download_bytes(self, info, format_id=None, kind="video",
                                 resolution=None):
        fmts = (info or {}).get("formats") or []

        def size(f):
            return f.get("filesize") or f.get("filesize_approx") or 0

        def is_audio(f):
            return (f.get("vcodec") in (None, "none")
                    and f.get("acodec") not in (None, "none"))

        best_audio = max([size(f) for f in fmts if is_audio(f)] + [0])
        if format_id is not None:
            for f in fmts:
                if str(f.get("format_id")) == str(format_id):
                    total = size(f)
                    if kind != "audio" and f.get("acodec") in (None, "none"):
                        total += best_audio
                    return total
        if kind == "audio":
            return best_audio
        vids = [f for f in fmts if f.get("vcodec") not in (None, "none")]
        cand = vids
        if resolution and str(resolution).lower() != "best":
            try:
                res = int(resolution)
                cand = [f for f in vids if (f.get("height") or 0) <= res] or vids
            except (TypeError, ValueError):
                pass
        return max([size(f) for f in cand] + [0]) + best_audio

    def _ensure_free_space(self, info, format_id=None, kind="video",
                           resolution=None):
        """Aviso de espacio ANTES de descargar; si no cabe, no se empieza.
        Margen: estimado +10% +50 MB (fusion temporal); sin estimado se
        exigen 100 MB libres. Si no se puede medir, no se bloquea."""
        try:
            free = shutil.disk_usage(str(self.get_downloads_folder())).free
        except Exception:
            return
        needed = self._estimate_download_bytes(info, format_id, kind, resolution)
        required = int(needed * 1.1) + 50 * 1024 * 1024 if needed else 100 * 1024 * 1024
        if free < required:
            raise Exception(
                f"No space left on device: se necesitan ~{required // (1024 * 1024)} MB "
                f"libres y quedan {free // (1024 * 1024)} MB.")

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
                wheel_sha256 = None
                upload_time = None
                for item in data.get("urls", []):
                    fn = item.get("filename", "")
                    if fn.endswith(".whl") and ("any" in fn or "py3" in fn):
                        wheel_url = item.get("url")
                        wheel_sha256 = (item.get("digests") or {}).get("sha256")
                        upload_time = item.get("upload_time_iso_8601", "")
                        break
                # Item 1: solo wheel https del CDN oficial de PyPI y con digest.
                host = urllib.parse.urlparse(wheel_url or "").hostname
                if host != "files.pythonhosted.org" or not wheel_sha256:
                    wheel_url = None
                    wheel_sha256 = None

                has_update = _version_tuple(latest_ver) > _version_tuple(current_ver)
                return {
                    "success": True,
                    "current_version": str(current_ver),
                    "latest_version": str(latest_ver),
                    "has_update": has_update,
                    "download_url": wheel_url,
                    "sha256": wheel_sha256,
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
                        has_upd = _version_tuple(gh_tag) > _version_tuple(current_ver)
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
        """Item 1: descarga verificada (SHA-256 de PyPI, host oficial),
        extraccion anti Zip-Slip, instalacion en staging validada y swap
        con respaldo: si algo falla, queda la version anterior funcionando."""
        tmp_wheel = None
        extract_tmp = None
        staging = None
        try:
            log_android("Iniciando actualizacion de yt-dlp...")
            check_res = self.check_ytdlp_update()
            download_url = check_res.get("download_url") if check_res.get("success") else None
            expected_sha256 = check_res.get("sha256") if check_res.get("success") else None
            target_version = check_res.get("latest_version")

            if not download_url or not expected_sha256:
                # Sin URL+digest verificables no se instala nada (fail-closed).
                pypi_url = "https://pypi.org/pypi/yt-dlp/json"
                req = urllib.request.Request(pypi_url, headers={"User-Agent": "WaiFox-Android-Updater"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    pypi_data = json.loads(resp.read().decode("utf-8"))
                    target_version = pypi_data.get("info", {}).get("version", target_version)
                    for item in pypi_data.get("urls", []):
                        fn = item.get("filename", "")
                        if fn.endswith(".whl") and ("any" in fn or "py3" in fn):
                            download_url = item.get("url")
                            expected_sha256 = (item.get("digests") or {}).get("sha256")
                            break

            host = urllib.parse.urlparse(download_url or "").hostname
            if (not download_url or host != "files.pythonhosted.org"
                    or not expected_sha256):
                return {"success": False,
                        "error": "No se pudo obtener un paquete de yt-dlp verificable (URL/digest de PyPI)."}

            tmp_wheel = self.cache_dir / f"ytdlp_{uuid.uuid4().hex[:6]}.whl"
            digest = hashlib.sha256()
            size = 0
            req = urllib.request.Request(download_url, headers={"User-Agent": "WaiFox-Android-Updater"})
            with urllib.request.urlopen(req, timeout=35) as resp, open(tmp_wheel, "wb") as f:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > 64 * 1024 * 1024:
                        raise Exception("Paquete yt-dlp demasiado grande.")
                    digest.update(chunk)
                    f.write(chunk)
            if digest.hexdigest().lower() != str(expected_sha256).lower():
                return {"success": False,
                        "error": "La descarga de yt-dlp no coincide con el SHA-256 publicado por PyPI; no se instalo."}
            log_android(f"Paquete yt-dlp verificado ({size} bytes). Extrayendo...")

            extract_tmp = Path(tempfile.mkdtemp(prefix="ytdlp_pkg_", dir=str(self.cache_dir)))
            with zipfile.ZipFile(tmp_wheel, "r") as z:
                _safe_extract_zip(z, extract_tmp)
            if not (extract_tmp / "yt_dlp").is_dir():
                return {"success": False, "error": "El paquete descargado no contiene el modulo yt_dlp."}

            # Validar en staging ANTES de tocar la instalacion actual:
            # version declarada == objetivo y sintaxis de todo el paquete.
            version_file = extract_tmp / "yt_dlp" / "version.py"
            declared = None
            if version_file.exists():
                m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']',
                              version_file.read_text(encoding="utf-8", errors="ignore"))
                declared = m.group(1) if m else None
            if target_version and declared and declared != str(target_version):
                return {"success": False,
                        "error": f"Version inesperada en el paquete ({declared} != {target_version}); no se instalo."}
            for py_file in (extract_tmp / "yt_dlp").rglob("*.py"):
                compile(py_file.read_bytes(), str(py_file.name), "exec")

            staging = self.activity_dir / f"ytdlp_update_new_{uuid.uuid4().hex[:6]}"
            shutil.copytree(extract_tmp, staging)
            dest_dir = self.activity_dir / "ytdlp_update"
            backup_dir = self.activity_dir / "ytdlp_update_backup"
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            had_previous = dest_dir.exists()
            if had_previous:
                os.rename(dest_dir, backup_dir)
            try:
                os.rename(staging, dest_dir)
                staging = None
            except Exception:
                if had_previous and backup_dir.exists() and not dest_dir.exists():
                    os.rename(backup_dir, dest_dir)
                raise

            def reload_ytdlp():
                global yt_dlp
                dest_str = str(dest_dir)
                if dest_str in sys.path:
                    sys.path.remove(dest_str)
                sys.path.insert(0, dest_str)
                for mod_name in [k for k in list(sys.modules)
                                 if k == "yt_dlp" or k.startswith("yt_dlp.")]:
                    sys.modules.pop(mod_name, None)
                importlib.invalidate_caches()
                import yt_dlp as fresh
                yt_dlp = fresh
                apply_ffmpeg_bridge()
                version_mod = importlib.import_module("yt_dlp.version")
                return getattr(version_mod, "__version__", None)

            try:
                new_v = reload_ytdlp()
                if not new_v or (target_version and str(new_v) != str(target_version)):
                    raise Exception(f"yt-dlp nuevo no importa como {target_version} (quedo {new_v})")
            except Exception as e:
                # Rollback: fuera el nuevo, vuelve el respaldo (o el de serie).
                log_android(f"yt-dlp nuevo invalido, restaurando anterior: {e}")
                shutil.rmtree(dest_dir, ignore_errors=True)
                if backup_dir.exists():
                    os.rename(backup_dir, dest_dir)
                try:
                    reload_ytdlp()
                except Exception:
                    pass
                return {"success": False,
                        "error": "La nueva version de yt-dlp no funciono y se restauro la anterior."}

            _info_cache.clear()
            log_android(f"yt-dlp actualizado con exito a v{new_v}!")
            return {
                "success": True,
                "new_version": str(new_v),
                "message": f"yt-dlp se ha actualizado correctamente a la version {new_v}."
            }
        except Exception as e:
            log_android(f"Error actualizando yt-dlp: {e}\n{traceback.format_exc()}")
            return {"success": False, "error": str(e)}
        finally:
            for p in (tmp_wheel, extract_tmp, staging):
                try:
                    if p and Path(p).is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    elif p and Path(p).exists():
                        Path(p).unlink()
                except Exception:
                    pass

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
        """Item 6: timeout, solo versiones MAYORES (semver) y URL de github.com."""
        try:
            url = f"https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}/releases/latest"
            req = urllib.request.Request(url, headers={"User-Agent": "WaiFox-Updater"})
            with urllib.request.urlopen(req, timeout=10) as response:
                data = json.loads(response.read().decode())
            new_version = data.get("tag_name") or data.get("name")
            if new_version:
                new_version = str(new_version).strip().lstrip("vV").strip()
            if new_version and _version_tuple(new_version) > _version_tuple(CURRENT_VERSION):
                html_url = str(data.get("html_url") or "")
                parsed = urllib.parse.urlparse(html_url)
                if parsed.scheme != "https" or parsed.hostname != "github.com":
                    html_url = f"https://github.com/{REPO_OWNER}/{REPO_NAME}/releases/latest"
                # Changelog limpio: sin la cola de firma/SHA que añade el
                # workflow tras "---".
                changelog = str(data.get("body") or "Sin notas de version.")
                changelog = changelog.split("\n---", 1)[0].strip()
                apk_url, apk_size = "", 0
                for asset in data.get("assets") or []:
                    name = str(asset.get("name") or "")
                    dl = str(asset.get("browser_download_url") or "")
                    parsed_dl = urllib.parse.urlparse(dl)
                    if name.lower().endswith(".apk") and parsed_dl.scheme == "https" \
                            and parsed_dl.hostname == "github.com":
                        apk_url, apk_size = dl, int(asset.get("size") or 0)
                        break
                return {
                    "update_available": True,
                    "new_version": new_version,
                    "url": html_url,
                    "changelog": changelog,
                    "apk_url": apk_url,
                    "apk_size": apk_size,
                }
            return {"update_available": False}
        except Exception as e:
            return {"update_available": False, "error": str(e)}

    def cancel_download(self):
        self._cancel_requested = True
        return {"success": True}

    def update_progress(self, percent, speed_text):
        if getattr(self, "_cancel_requested", False):
            self._cancel_requested = False
            raise Exception("Descarga cancelada por el usuario")
        self._last_progress_at = time.time()
        try:
            js = f"window.backendUpdateProgress({json.dumps(percent)}, {json.dumps(str(speed_text))});"
            self.activity.evaluateJavascriptString(js)

            # Enviar actualización para la notificación en Android
            title = getattr(self, "current_download_title", "WaiFox - Descargando...")
            js_notif = f"if(window.AndroidApp && window.AndroidApp.update_notification) {{ window.AndroidApp.update_notification({json.dumps(str(title))}, {json.dumps(percent)}, {json.dumps(str(speed_text))}); }}"
            self.activity.evaluateJavascriptString(js_notif)
        except:
            pass

    def show_message(self, text, msg_type="info"):
        try:
            js = f"window.backendShowMessage({json.dumps(str(text))}, {json.dumps(str(msg_type))});"
            self.activity.evaluateJavascriptString(js)
        except:
            pass

    def _check_ytdlp_update_hint(self):
        """Tras un error, revisa en segundo plano si hay yt-dlp nuevo y avisa en la UI."""
        def task():
            try:
                res = self.check_ytdlp_update()
                if res and res.get("has_update"):
                    ver = str(res.get("latest_version") or "")
                    js = f"if(window.backendYtdlpUpdateHint) window.backendYtdlpUpdateHint({json.dumps(ver)});"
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
            if thumb_url and str(thumb_url).startswith("https://"):
                try:
                    tmp_thumb = self.cache_dir / f"thumb_{uuid.uuid4().hex[:8]}.jpg"
                    req = urllib.request.Request(thumb_url, headers={'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req, timeout=10) as response:
                        ctype = ""
                        try:
                            ctype = response.headers.get_content_type() or ""
                        except Exception:
                            pass
                        if ctype and not ctype.startswith("image/"):
                            raise Exception(f"miniatura no es imagen ({ctype})")
                        # Limite 5 MB y magic bytes de imagen real.
                        data = response.read(5 * 1024 * 1024 + 1)
                        if len(data) > 5 * 1024 * 1024:
                            raise Exception("miniatura demasiado grande")
                        if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"
                                or data[:4] == b"GIF8"
                                or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")):
                            raise Exception("miniatura con formato no reconocido")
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

            log_android("Finalizando archivo con metadatos")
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
                    # temp_out puede ser parcial: nunca entregar eso como bueno.
                    return input_path

            if temp_out and temp_out.exists() and temp_out.stat().st_size > 0:
                # Item 14: el original solo se sustituye con el reemplazo ya
                # copiado junto al destino (rename atomico); si algo falla
                # antes, la descarga original queda intacta.
                _atomic_replace_file(temp_out, input_path)
                temp_out = None
            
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
                log_android("MediaScanner notificado")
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
            try:
                if 'tmp_thumb' in locals() and tmp_thumb and tmp_thumb.exists():
                    tmp_thumb.unlink()
            except Exception:
                pass
            if temp_out and temp_out.exists() and temp_out.stat().st_size == 0:
                try:
                    temp_out.unlink()
                except Exception:
                    pass

    def _get_sponsor_segments(self, video_id):
        try:
            if not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", str(video_id or "")):
                return []
            url = ("https://sponsor.ajay.app/api/skipSegments?videoID="
                   + urllib.parse.quote(str(video_id), safe=""))
            req = urllib.request.Request(url, headers={"User-Agent": "WaiFox-Android"})
            with urllib.request.urlopen(req, timeout=10) as response:
                data = json.loads(response.read(1024 * 1024).decode())
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _cut_sponsors(self, input_file, video_id, total_duration):
        """Recorta segmentos SponsorBlock. Item 13: segmentos ordenados/
        fusionados y acotados; si CUALQUIER parte falla se devuelve el
        original intacto (antes se concatenaba el resto perdiendo trozos)."""
        tmpdir = None
        input_file = Path(input_file)
        try:
            if not total_duration or float(total_duration) <= 0:
                return input_file
            total_duration = float(total_duration)
            segs = self._get_sponsor_segments(video_id)
            if not segs:
                return input_file
            ff = get_ffmpeg_path()
            if not ff:
                return input_file

            # Normalizar: parsear, acotar a [0, duracion], ordenar, fusionar.
            spans = []
            for seg in segs:
                if not isinstance(seg, dict):
                    continue
                if isinstance(seg.get("segment"), (list, tuple)) and len(seg["segment"]) == 2:
                    start, end = seg["segment"]
                else:
                    start, end = seg.get("start"), seg.get("end")
                try:
                    start, end = float(start), float(end)
                except (TypeError, ValueError):
                    continue
                start = max(0.0, min(start, total_duration))
                end = max(0.0, min(end, total_duration))
                if end > start:
                    spans.append((start, end))
            if not spans:
                return input_file
            spans.sort()
            merged = [list(spans[0])]
            for start, end in spans[1:]:
                if start <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], end)
                else:
                    merged.append([start, end])

            keeps = []
            last = 0.0
            for start, end in merged:
                if start > last:
                    keeps.append((last, start))
                last = max(last, end)
            if last < total_duration:
                keeps.append((last, total_duration))
            if not keeps:
                return input_file

            ext = input_file.suffix.lower() or ".mp4"
            tmpdir = Path(tempfile.mkdtemp(prefix="sb_"))
            parts = []
            for idx, (seg_start, seg_end) in enumerate(keeps):
                outp = tmpdir / f"part{idx}{ext}"
                cmd = [ff, "-y", "-i", str(input_file),
                       "-ss", str(seg_start), "-to", str(seg_end),
                       "-c", "copy", str(outp)]
                run_ffmpeg(cmd)  # si falla, excepcion -> original intacto
                if not outp.exists() or outp.stat().st_size == 0:
                    raise Exception(f"parte {idx} de SponsorBlock vacia")
                parts.append(outp)

            listfile = tmpdir / "list.txt"
            with open(listfile, "w", encoding="utf-8") as lf:
                for p in parts:
                    lf.write("file '%s'\n" % str(p).replace("'", "'\\''"))

            final = tmpdir / f"cut{ext}"
            run_ffmpeg([ff, "-y", "-f", "concat", "-safe", "0",
                        "-i", str(listfile), "-c", "copy", str(final)])
            if not final.exists() or final.stat().st_size == 0:
                raise Exception("concat de SponsorBlock vacio")
            _atomic_replace_file(final, input_file)
            return input_file
        except Exception as e:
            log_android(f"_cut_sponsors failed, se conserva el original: {e}")
            return input_file
        finally:
            if tmpdir:
                shutil.rmtree(tmpdir, ignore_errors=True)

    def _probe_video_codec(self, path):
        """Codec de video via FFprobeKit (subprocess con /system/bin/true no
        probaba nada: era el bug del item 2). None si no se puede saber."""
        try:
            from com.arthenica.ffmpegkit import FFprobeKit
            session = FFprobeKit.executeWithArguments([
                "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=codec_name", "-of", "csv=p=0",
                str(path)])
            out = ""
            try:
                out = str(session.getOutput() or "")
            except Exception:
                pass
            if not out:
                out = session.getAllLogsAsString() or ""
            m = re.search(r"\b(av1|h264|hevc|vp9|vp8|mpeg4)\b", out.lower())
            return m.group(1) if m else None
        except Exception:
            return None

    def _manual_merge(self, video_path, audio_path, output_path, ff):
        """Item 2: antes construia el comando sin ruta de salida y lo
        ejecutaba con subprocess sobre /system/bin/true (nunca generaba el
        archivo). Ahora run_ffmpeg() (puente FFmpegKit) con salida, y
        reintentos de codec si el copy falla."""
        log_android("manual merge: intentando fusion video+audio")
        vcodec = self._probe_video_codec(video_path)
        transcode = ["-c:v", "libx264", "-preset", "fast", "-crf", "23"]
        if is_incompatible_codec(vcodec or ""):
            log_android(f"manual merge transcodifica codec incompatible {vcodec}")
            attempts = [transcode + ["-c:a", "aac", "-b:a", "192k"]]
        else:
            attempts = [
                ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k"],
                transcode + ["-c:a", "aac", "-b:a", "192k"],
                ["-c:v", "copy", "-c:a", "mp3", "-b:a", "192k"],
            ]
        last_error = None
        for codec_args in attempts:
            cmd = [ff, "-y", "-i", str(video_path), "-i", str(audio_path),
                   "-map", "0:v:0", "-map", "1:a:0"] + codec_args + [
                   "-movflags", "+faststart", str(output_path)]
            try:
                run_ffmpeg(cmd)
                if Path(output_path).exists() and Path(output_path).stat().st_size > 0:
                    return Path(output_path)
                last_error = "salida vacia"
            except Exception as e:
                last_error = str(e)
                log_android("manual merge: intento fallido, probando otro codec")
        raise Exception(f"manual merge failed: {last_error}")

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
                raise  # el except externo reporta una sola vez (item 3)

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
            self._ensure_free_space(info, format_id, kind="audio")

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
            if mp4_path.exists() and mp4_path.stat().st_size > 0:
                try:
                    mkv_path.unlink()
                except Exception:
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

            ff = get_ffmpeg_path()
            log_android(f"Using FFmpeg bridge: {ff}")

            use_sb = self.settings.get("sponsorblock", False)
            had_error = False
            errors = []
            av1_skipped = 0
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
                            log_android("Playlist video: usando URL limpia del video")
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

                    ff = get_ffmpeg_path()
                    log_android(f"Using FFmpeg bridge: {ff}")

                    v_id = info.get("id")
                    dur = info.get("duration")
                    title = info.get("title") or "video"
                    safe_title = sanitize_filename(title)
                    self._ensure_free_space(
                        info, None,
                        kind="audio" if download_type == "audio" else "video",
                        resolution=resolution)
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
                                    log_android("Best format fallback successful")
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
            self._ensure_free_space(info, format_id)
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
            log_android(f"download_direct formato={ydl_opts.get('format')} merge={ydl_opts.get('merge_output_format')}")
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
                self._report_to_discord("Merge", video_url, f"Merge {video_format_id}", error="No FFmpeg")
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
                        if fmt.get("vcodec") == "none":
                            self._report_to_discord(title, video_url, f"Merge {video_format_id}", error="Formato de video inválido (sin pista de video)")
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
                # Twitter/X y otros: formatos progresivos con acodec
                # desconocido (None), no "none": el archivo ya trae audio.
                # Descarga directa en vez de fallar con "Sin audio".
                log_android("start_merge: sin audio explicito, descarga directa")
                return self.download_direct(video_url, video_format_id)
            audios.sort(key=lambda x: x.get("abr") or 0, reverse=True)
            audio_id = audios[0]["format_id"]
            self._ensure_free_space(info, video_format_id)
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
                    f"start_merge: falta video o audio (vf={bool(vf)}, af={bool(af)}, "
                    f"archivos={len(list(tmpdir.iterdir()))})"
                )
                self._report_to_discord(title, video_url, f"Merge {video_format_id}", error="Error descarga: falta video o audio tras descargar")
                return self._error_result("Error descarga")
            if vf.suffix.lower() in (".jpg", ".jpeg", ".webp", ".png"):
                log_android("start_merge: el archivo de video parece una imagen")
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
