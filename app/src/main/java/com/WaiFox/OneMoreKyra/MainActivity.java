package com.WaiFox.OneMoreKyra;

import android.annotation.SuppressLint;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.media.MediaScannerConnection;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.DocumentsContract;
import android.view.View;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import androidx.activity.OnBackPressedCallback;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.app.ActivityCompat;
import androidx.core.content.ContextCompat;
import androidx.core.content.FileProvider;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsControllerCompat;
import androidx.webkit.WebSettingsCompat;
import androidx.webkit.WebViewFeature;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class MainActivity extends AppCompatActivity {
    private WebView webView;
    private PyObject api;
    private PyObject jsonModule;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final ExecutorService bridgeExecutor = Executors.newCachedThreadPool();
    private static final int PERMISSION_REQUEST_CODE = 1001;
    private static final int FOLDER_PICKER_REQUEST_CODE = 9999;
    private String pendingCallId = null;
    private String pendingSharedUrl = null;
    private boolean pageLoaded = false;
    private volatile File pendingInstallApk = null;
    private volatile boolean updateDownloading = false;

    // Ajuste cacheado: update_notification llega con cada hook de progreso y
    // no debe llamar a Python (get_settings) en cada uno.
    private volatile boolean backgroundDownloadsEnabled = true;
    private long lastNotificationAt = 0;
    private int lastNotificationProgress = -1;

    private final BroadcastReceiver cancelReceiver = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            evaluateJavascriptString(
                    "if(window.cancelActiveDownload){window.cancelActiveDownload();}");
        }
    };

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        if (!Python.isStarted()) {
            Python.start(new AndroidPlatform(this));
        }
        Python py = Python.getInstance();
        jsonModule = py.getModule("json");
        PyObject mainModule = py.getModule("main");

        String defaultDownloads = new File(
                Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS),
                "WaiFox").getAbsolutePath();

        api = mainModule.callAttr("Api", defaultDownloads, this);
        refreshBackgroundDownloadsCache();
        checkPermissions();

        ContextCompat.registerReceiver(this, cancelReceiver,
                new IntentFilter(DownloadForegroundService.ACTION_CANCEL),
                ContextCompat.RECEIVER_NOT_EXPORTED);

        webView = findViewById(R.id.webView);
        setupEdgeToEdge();

        // LAYER_TYPE_HARDWARE da a la GPU un buffer nativo (ANB) correcto,
        // evitando el spam de errores 'Null anb' del driver Xiaomi/MediaTek GPUAUX.
        webView.setLayerType(View.LAYER_TYPE_HARDWARE, null);

        WebSettings settings = webView.getSettings();
        if (WebViewFeature.isFeatureSupported(WebViewFeature.FORCE_DARK)) {
            WebSettingsCompat.setForceDark(settings, WebSettingsCompat.FORCE_DARK_OFF);
        }
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setAllowFileAccess(true);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                pageLoaded = true;
                deliverPendingSharedUrl();
            }

            @Override
            public boolean onRenderProcessGone(WebView view,
                                               android.webkit.RenderProcessGoneDetail detail) {
                // Renderer muerto (p. ej. al minimizar): sin esto la
                // pantalla queda en blanco para siempre. Recrear la
                // actividad crea un WebView nuevo y recarga la UI.
                pageLoaded = false;
                mainHandler.post(() -> recreate());
                return true;
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String url = request.getUrl().toString();
                if (url.startsWith("http://") || url.startsWith("https://")) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                    } catch (Exception ignored) {
                    }
                    return true;
                }
                return false;
            }
        });
        webView.setWebChromeClient(new WebChromeClient());
        webView.addJavascriptInterface(new AndroidAppInterface(), "AndroidApp");
        setupBackPress();

        handleShareIntent(getIntent());
        webView.loadUrl("file:///android_asset/index.html");
    }

    /** targetSdk 35: Android 15 dibuja edge-to-edge por defecto. Se aplica en
     *  todas las versiones (minSdk 26) con padding de insets para que la UI
     *  web no quede bajo la barra de estado/navegacion. */
    private void setupEdgeToEdge() {
        WindowCompat.setDecorFitsSystemWindows(getWindow(), false);
        View root = (View) webView.getParent();
        ViewCompat.setOnApplyWindowInsetsListener(root, (v, insets) -> {
            androidx.core.graphics.Insets bars =
                    insets.getInsets(WindowInsetsCompat.Type.systemBars());
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            return WindowInsetsCompat.CONSUMED;
        });
        setSystemBarsDark(false);
    }

    private void setSystemBarsDark(boolean dark) {
        WindowInsetsControllerCompat controller =
                WindowCompat.getInsetsController(getWindow(), getWindow().getDecorView());
        controller.setAppearanceLightStatusBars(!dark);
        controller.setAppearanceLightNavigationBars(!dark);
    }

    private void setupBackPress() {
        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                if (webView == null) {
                    finish();
                    return;
                }
                webView.evaluateJavascript(
                        "(window.__waifoxHandleBack ? window.__waifoxHandleBack() : 'exit')",
                        value -> {
                            if (value != null && value.contains("modal")) {
                                // La UI ya cerro el modal superior.
                            } else if (value != null && value.contains("downloading")) {
                                // No matar la descarga: minimizar como Home.
                                moveTaskToBack(true);
                            } else {
                                finish();
                            }
                        });
            }
        });
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleShareIntent(intent);
    }

    private void handleShareIntent(Intent intent) {
        if (intent == null || !Intent.ACTION_SEND.equals(intent.getAction())) return;
        String text = intent.getStringExtra(Intent.EXTRA_TEXT);
        if (text == null) return;
        Matcher m = Pattern.compile("https?://[^\\s]+").matcher(text);
        if (m.find()) {
            pendingSharedUrl = m.group().replaceAll("[)\\]}>\"']+$", "");
            deliverPendingSharedUrl();
        }
    }

    private void deliverPendingSharedUrl() {
        if (!pageLoaded || pendingSharedUrl == null || webView == null) return;
        String url = pendingSharedUrl;
        pendingSharedUrl = null;
        evaluateJavascriptString("if(window.handleSharedUrl){window.handleSharedUrl("
                + JSONObject.quote(url) + ");}");
    }

    /** Llamado desde Python por reflexion: no renombrar (keep en proguard-rules.pro). */
    public void evaluateJavascriptString(String js) {
        mainHandler.post(() -> {
            if (webView != null) {
                try {
                    webView.evaluateJavascript(js, null);
                } catch (Exception ignored) {
                }
            }
        });
    }

    private void refreshBackgroundDownloadsCache() {
        bridgeExecutor.execute(() -> {
            try {
                String value = api.callAttr("get_settings")
                        .callAttr("get", "backgroundDownloads", true).toString();
                backgroundDownloadsEnabled = !("false".equals(value) || "False".equals(value));
            } catch (Exception ignored) {
            }
        });
    }

    public class AndroidAppInterface {
        private String toJsonString(PyObject obj) {
            if (obj == null) return "null";
            return jsonModule.callAttr("dumps", obj).toString();
        }

        /** Unica via hacia Python: asincrona y con allowlist. Los metodos
         *  sincronos antiguos (get_video_info, download_direct, ...) se
         *  retiraron: bloqueaban el hilo JS y la UI ya no los usaba. */
        @JavascriptInterface
        public void executeAsync(String method, String callId, String jsonArgs) {
            java.util.Set<String> allowed = new java.util.HashSet<>(java.util.Arrays.asList(
                    "get_settings", "save_theme", "save_sponsorblock", "save_autoClipboard",
                    "save_compatToggle", "save_backgroundDownloads", "get_app_info",
                    "check_for_updates", "get_video_info", "convert_audio", "download_direct",
                    "start_merge", "download_multiple", "check_ytdlp_update", "update_ytdlp",
                    "get_ytdlp_version", "read_clipboard", "select_download_folder",
                    "log_to_android", "cancel_download", "save_ytdlpAutoUpdate", "get_announcements"));
            if (method == null || !allowed.contains(method)) return;
            if (callId == null || !callId.matches("[A-Za-z0-9_]{1,64}")) return;
            if ("save_backgroundDownloads".equals(method)) {
                backgroundDownloadsEnabled = jsonArgs != null && jsonArgs.contains("true");
            }
            if ("select_download_folder".equals(method)) {
                mainHandler.post(() -> {
                    pendingCallId = callId;
                    Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
                    startActivityForResult(i, FOLDER_PICKER_REQUEST_CODE);
                });
                return;
            }
            bridgeExecutor.execute(() -> {
                String resultJson;
                try {
                    PyObject pyArgs = jsonModule.callAttr("loads", jsonArgs);
                    int len = pyArgs.callAttr("__len__").toInt();
                    Object[] params = new Object[len];
                    for (int i = 0; i < len; i++) {
                        params[i] = pyArgs.callAttr("__getitem__", i);
                    }
                    PyObject result = api.callAttr(method, params);
                    resultJson = toJsonString(result);
                } catch (Exception e) {
                    android.util.Log.e("JS-Bridge", "Error executing " + method);
                    resultJson = "{\"error\": " + JSONObject.quote(
                            e.getMessage() == null ? "error" : e.getMessage()) + "}";
                }
                final String finalJson = resultJson;
                mainHandler.post(() -> {
                    if (webView != null) {
                        webView.evaluateJavascript(
                                "if(window.resolveNativeCall){window.resolveNativeCall('"
                                        + callId + "', " + finalJson + ");}", null);
                    }
                });
            });
        }

        @JavascriptInterface
        public void open_url(String url) {
            if (url == null || !url.startsWith("https://")) return;
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
            } catch (Exception ignored) {
            }
        }

        /** Descarga el APK de la release e instala sin salir de la app. */
        @JavascriptInterface
        public void download_and_install_update(String url) {
            if (url == null || !url.startsWith("https://github.com/")) {
                updateDownloadProgress(-1, "Enlace de actualización no válido", true);
                return;
            }
            if (updateDownloading) return;
            updateDownloading = true;
            bridgeExecutor.execute(() -> {
                HttpURLConnection conn = null;
                try {
                    File dir = new File(getCacheDir(), "updates");
                    if (!dir.exists()) dir.mkdirs();
                    File apk = new File(dir, "WaiFox-update.apk");
                    conn = (HttpURLConnection) new URL(url).openConnection();
                    conn.setConnectTimeout(20000);
                    conn.setReadTimeout(60000);
                    conn.setRequestProperty("User-Agent", "WaiFox-Updater");
                    conn.setInstanceFollowRedirects(true);
                    int code = conn.getResponseCode();
                    if (code < 200 || code >= 300) throw new Exception("HTTP " + code);
                    long total = conn.getContentLengthLong();
                    long done = 0;
                    int lastPct = -1;
                    try (InputStream in = conn.getInputStream();
                         FileOutputStream out = new FileOutputStream(apk)) {
                        byte[] buf = new byte[65536];
                        int n;
                        while ((n = in.read(buf)) != -1) {
                            out.write(buf, 0, n);
                            done += n;
                            int pct = total > 0 ? (int) (done * 100 / total) : -1;
                            if (pct != lastPct) {
                                lastPct = pct;
                                updateDownloadProgress(pct,
                                        "Descargando actualización… " + (pct >= 0 ? pct + "%" : ""), false);
                            }
                        }
                    }
                    if (apk.length() < 1000000) throw new Exception("APK incompleto");
                    pendingInstallApk = apk;
                    updateDownloadProgress(100, "Descarga lista, instalando…", false);
                    mainHandler.post(MainActivity.this::installPendingUpdate);
                } catch (Exception e) {
                    updateDownloadProgress(-1,
                            "No se pudo descargar la actualización. Inténtalo de nuevo.", true);
                } finally {
                    if (conn != null) conn.disconnect();
                    updateDownloading = false;
                }
            });
        }

        /** Abrir un archivo descargado con la app que elija el usuario.
         *  MediaScanner da un Uri de MediaStore sin necesitar READ_MEDIA_*
         *  ni FileProvider; solo rutas de almacenamiento externo y
         *  extensiones multimedia conocidas. */
        @JavascriptInterface
        public void open_file(String path) {
            String mime = mediaMimeFor(path);
            if (mime == null || !isExternalStoragePath(path)) {
                toast("No se pudo abrir el archivo");
                return;
            }
            MediaScannerConnection.scanFile(MainActivity.this,
                    new String[]{path}, new String[]{mime},
                    (scannedPath, uri) -> mainHandler.post(() -> {
                        if (uri == null) {
                            toast("No se pudo abrir el archivo");
                            return;
                        }
                        Intent view = new Intent(Intent.ACTION_VIEW);
                        view.setDataAndType(uri, mime);
                        view.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                                | Intent.FLAG_ACTIVITY_NEW_TASK);
                        try {
                            startActivity(view);
                        } catch (Exception e) {
                            toast("No hay una app para abrir este archivo");
                        }
                    }));
        }

        /** Abrir la carpeta de descargas en el explorador de archivos. */
        @JavascriptInterface
        public void open_folder(String path) {
            String docId = documentIdFor(path);
            if (docId == null) {
                toast("No se pudo abrir la carpeta");
                return;
            }
            Uri treeUri = DocumentsContract.buildTreeDocumentUri(
                    "com.android.externalstorage.documents", docId);
            // 1) DocumentsUI/My Files con URI de arbol (la de documento
            //    suelto no la abre Samsung: "No se pudo abrir la carpeta").
            Intent view = new Intent(Intent.ACTION_VIEW);
            view.setDataAndType(treeUri, "vnd.android.document/directory");
            view.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                    | Intent.FLAG_ACTIVITY_NEW_TASK);
            try {
                startActivity(view);
                return;
            } catch (Exception ignored) {
            }
            // 2) Selector de documentos abierto en esa carpeta.
            try {
                Intent picker = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
                picker.putExtra(DocumentsContract.EXTRA_INITIAL_URI, treeUri);
                picker.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(picker);
                return;
            } catch (Exception ignored) {
            }
            // 3) Ultimo recurso: documento suelto.
            try {
                Intent doc = new Intent(Intent.ACTION_VIEW);
                doc.setDataAndType(DocumentsContract.buildDocumentUri(
                        "com.android.externalstorage.documents", docId),
                        "vnd.android.document/directory");
                doc.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(doc);
            } catch (Exception e) {
                toast("No se pudo abrir la carpeta");
            }
        }

        @JavascriptInterface
        public void set_system_bars(boolean dark) {
            mainHandler.post(() -> setSystemBarsDark(dark));
        }

        @JavascriptInterface
        public void show_toast(String text) {
            mainHandler.post(() -> Toast.makeText(
                    MainActivity.this, text, Toast.LENGTH_SHORT).show());
        }

        @JavascriptInterface
        public void log(String tag, String message) {
            if (message == null) return;
            String safe = message.length() > 1000 ? message.substring(0, 1000) : message;
            android.util.Log.d(tag == null ? "WaiFox" : tag, safe);
        }

        @JavascriptInterface
        public void update_notification(String title, int progress, String message) {
            if (!backgroundDownloadsEnabled) return;
            boolean finishing = progress >= 100 || progress < 0;
            long now = SystemClock.elapsedRealtime();
            // Maximo ~4 actualizaciones/segundo; el cierre siempre pasa.
            if (!finishing && (now - lastNotificationAt < 250
                    || progress == lastNotificationProgress)) {
                return;
            }
            lastNotificationAt = now;
            lastNotificationProgress = progress;

            if (Build.VERSION.SDK_INT >= 33
                    && ContextCompat.checkSelfPermission(MainActivity.this,
                    android.Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED) {
                return;
            }
            mainHandler.post(() -> {
                Intent serviceIntent = new Intent(
                        MainActivity.this, DownloadForegroundService.class);
                try {
                    if (finishing) {
                        // Parar sin startForegroundService: evita el crash de
                        // "servicio en primer plano que nunca arranco".
                        stopService(serviceIntent);
                    } else {
                        serviceIntent.putExtra("title", title);
                        serviceIntent.putExtra("progress", progress);
                        serviceIntent.putExtra("message", message);
                        ContextCompat.startForegroundService(MainActivity.this, serviceIntent);
                    }
                } catch (Exception ignored) {
                }
            });
        }
    }

    private void updateDownloadProgress(int pct, String text, boolean error) {
        mainHandler.post(() -> {
            if (webView != null) {
                webView.evaluateJavascript(
                        "if(window.backendUpdateDownloadProgress){window.backendUpdateDownloadProgress("
                                + pct + "," + JSONObject.quote(text) + "," + error + ");}", null);
            }
        });
    }

    private void installPendingUpdate() {
        File apk = pendingInstallApk;
        if (apk == null || !apk.exists()) return;
        // Android 8+: permiso por app para instalar; si falta, ajustes y
        // al volver (onResume) se reintenta solo.
        if (Build.VERSION.SDK_INT >= 26 && !getPackageManager().canRequestPackageInstalls()) {
            toast("Permite instalar actualizaciones de WaiFox y vuelve a la app");
            try {
                Intent settings = new Intent(
                        android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + getPackageName()));
                startActivity(settings);
            } catch (Exception e) {
                updateDownloadProgress(-1, "No se pudo abrir el permiso de instalación", true);
            }
            return;
        }
        try {
            Uri uri = FileProvider.getUriForFile(
                    this, getPackageName() + ".fileprovider", apk);
            Intent install = new Intent(Intent.ACTION_VIEW);
            install.setDataAndType(uri, "application/vnd.android.package-archive");
            install.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                    | Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(install);
            pendingInstallApk = null;
        } catch (Exception e) {
            updateDownloadProgress(-1, "No se pudo iniciar la instalación", true);
        }
    }

    private void toast(String text) {
        mainHandler.post(() -> Toast.makeText(this, text, Toast.LENGTH_SHORT).show());
    }

    private boolean isExternalStoragePath(String path) {
        if (path == null) return false;
        try {
            String canonical = new File(path).getCanonicalPath();
            String root = Environment.getExternalStorageDirectory().getCanonicalPath();
            return canonical.startsWith(root + File.separator)
                    || canonical.startsWith("/storage/");
        } catch (Exception e) {
            return false;
        }
    }

    private String mediaMimeFor(String path) {
        if (path == null) return null;
        String lower = path.toLowerCase(Locale.ROOT);
        if (lower.endsWith(".mp4") || lower.endsWith(".m4v")) return "video/mp4";
        if (lower.endsWith(".mkv")) return "video/x-matroska";
        if (lower.endsWith(".webm")) return "video/webm";
        if (lower.endsWith(".mov")) return "video/quicktime";
        if (lower.endsWith(".avi")) return "video/x-msvideo";
        if (lower.endsWith(".mp3")) return "audio/mpeg";
        if (lower.endsWith(".m4a")) return "audio/mp4";
        if (lower.endsWith(".aac")) return "audio/aac";
        if (lower.endsWith(".ogg") || lower.endsWith(".opus")) return "audio/ogg";
        if (lower.endsWith(".wav")) return "audio/wav";
        if (lower.endsWith(".flac")) return "audio/flac";
        return null;
    }

    /** /storage/emulated/0/Download/WaiFox -> primary:Download/WaiFox
     *  /storage/XXXX-XXXX/Carpeta -> XXXX-XXXX:Carpeta */
    private String documentIdFor(String path) {
        if (path == null) return null;
        try {
            String canonical = new File(path).getCanonicalPath();
            String root = Environment.getExternalStorageDirectory().getCanonicalPath();
            if (canonical.equals(root)) return "primary:";
            if (canonical.startsWith(root + File.separator)) {
                return "primary:" + canonical.substring(root.length() + 1);
            }
            if (canonical.startsWith("/storage/")) {
                String rest = canonical.substring("/storage/".length());
                int slash = rest.indexOf('/');
                if (slash > 0) {
                    return rest.substring(0, slash) + ":" + rest.substring(slash + 1);
                }
            }
        } catch (Exception ignored) {
        }
        return null;
    }

    private void checkPermissions() {
        // Solo permisos de ejecucion reales: INTERNET es normal, READ_MEDIA_*
        // no se necesita (la app escribe, no lee la galeria).
        java.util.List<String> needed = new java.util.ArrayList<>();
        if (Build.VERSION.SDK_INT >= 33) {
            needed.add(android.Manifest.permission.POST_NOTIFICATIONS);
        } else if (Build.VERSION.SDK_INT <= 29) {
            needed.add(android.Manifest.permission.WRITE_EXTERNAL_STORAGE);
        }
        java.util.List<String> missing = new java.util.ArrayList<>();
        for (String p : needed) {
            if (ContextCompat.checkSelfPermission(this, p)
                    != PackageManager.PERMISSION_GRANTED) {
                missing.add(p);
            }
        }
        if (!missing.isEmpty()) {
            ActivityCompat.requestPermissions(
                    this, missing.toArray(new String[0]), PERMISSION_REQUEST_CODE);
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != PERMISSION_REQUEST_CODE) return;
        for (int i = 0; i < permissions.length; i++) {
            if (android.Manifest.permission.WRITE_EXTERNAL_STORAGE.equals(permissions[i])
                    && grantResults[i] != PackageManager.PERMISSION_GRANTED) {
                Toast.makeText(this, "Sin permiso de almacenamiento no se puede descargar",
                        Toast.LENGTH_LONG).show();
            }
            // POST_NOTIFICATIONS denegado solo quita la notificacion de progreso.
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != FOLDER_PICKER_REQUEST_CODE || pendingCallId == null) return;
        String pathResult = null;
        if (resultCode == RESULT_OK && data != null && data.getData() != null) {
            Uri uri = data.getData();
            final int takeFlags = data.getFlags()
                    & (Intent.FLAG_GRANT_READ_URI_PERMISSION
                    | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            try {
                getContentResolver().takePersistableUriPermission(uri, takeFlags);
            } catch (Exception ignored) {
            }
            String docId = DocumentsContract.getTreeDocumentId(uri);
            if (docId != null && docId.startsWith("primary:")) {
                pathResult = Environment.getExternalStorageDirectory().getAbsolutePath()
                        + "/" + docId.substring(8);
            } else {
                Toast.makeText(this,
                        "Por favor seleccione una carpeta en el almacenamiento interno principal",
                        Toast.LENGTH_LONG).show();
            }
        }
        if (pathResult != null && !pathResult.isEmpty()) {
            api.callAttr("save_download_folder", pathResult);
            evaluateJavascriptString("if(window.resolveNativeCall){window.resolveNativeCall('"
                    + pendingCallId + "', {\"success\":true,\"path\":"
                    + JSONObject.quote(pathResult) + "});}");
        } else {
            evaluateJavascriptString("if(window.resolveNativeCall){window.resolveNativeCall('"
                    + pendingCallId + "', {\"error\": \"Cancelado\"});}");
        }
        pendingCallId = null;
    }

    @Override
    protected void onPause() {
        if (webView != null) webView.onPause();
        super.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (pendingInstallApk != null) installPendingUpdate();
        if (webView != null) {
            webView.onResume();
            // Repintar tras minimizar: sin esto algunos GPU dejan el
            // WebView en blanco al volver.
            webView.requestLayout();
            webView.invalidate();
            mainHandler.postDelayed(() -> {
                if (webView != null) {
                    webView.invalidate();
                    if (!pageLoaded) {
                        webView.loadUrl("file:///android_asset/index.html");
                    }
                }
            }, 300);
        }
    }

    @Override
    protected void onDestroy() {
        try {
            unregisterReceiver(cancelReceiver);
        } catch (Exception ignored) {
        }
        if (webView != null) {
            webView.stopLoading();
            webView.removeJavascriptInterface("AndroidApp");
            View parent = (View) webView.getParent();
            if (parent instanceof android.view.ViewGroup) {
                ((android.view.ViewGroup) parent).removeView(webView);
            }
            webView.destroy();
            webView = null;
        }
        bridgeExecutor.shutdown();
        super.onDestroy();
    }
}
