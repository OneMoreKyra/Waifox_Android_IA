package com.WaiFox.OneMoreKyra;

import android.annotation.SuppressLint;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.webkit.JavascriptInterface;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;
import android.view.View;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import androidx.core.app.NotificationCompat;
import androidx.core.app.NotificationManagerCompat;


import androidx.appcompat.app.AppCompatActivity;
import androidx.webkit.WebSettingsCompat;
import androidx.webkit.WebViewFeature;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

public class MainActivity extends AppCompatActivity {
    private WebView webView;
    private PyObject api;
    private PyObject jsonModule;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private static final int PERMISSION_REQUEST_CODE = 1001;
    private static final int FOLDER_PICKER_REQUEST_CODE = 9999;
    private String pendingCallId = null;
    private static final String CHANNEL_ID = "download_channel";

    private void createNotificationChannel() {
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O) {
            CharSequence name = "Descargas en segundo plano";
            String description = "Notificaciones de progreso de descargas";
            int importance = NotificationManager.IMPORTANCE_LOW;
            NotificationChannel channel = new NotificationChannel(CHANNEL_ID, name, importance);
            channel.setDescription(description);
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null) nm.createNotificationChannel(channel);
        }
    }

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
        
        String defaultDownloads = new java.io.File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "WaiFox").getAbsolutePath();
        
        api = mainModule.callAttr("Api", defaultDownloads, this);

        createNotificationChannel();
        checkPermissions();

        webView = findViewById(R.id.webView);
        
        // LAYER_TYPE_HARDWARE da a la GPU un buffer nativo (ANB) correcto,
        // evitando el spam de errores 'Null anb' del driver Xiaomi/MediaTek GPUAUX.
        webView.setLayerType(View.LAYER_TYPE_HARDWARE, null);
        
        WebSettings settings = webView.getSettings();
        
        // Uso correcto de WebSettingsCompat para evitar advertencias de targetSdkVersion >= 33
        if (WebViewFeature.isFeatureSupported(WebViewFeature.FORCE_DARK)) {
            WebSettingsCompat.setForceDark(settings, WebSettingsCompat.FORCE_DARK_OFF);
        }
        
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW); // IA: era ALWAYS_ALLOW
        settings.setAllowFileAccess(true);
        settings.setAllowFileAccessFromFileURLs(false); // IA: era true
        settings.setAllowUniversalAccessFromFileURLs(false); // IA: era true

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean onRenderProcessGone(WebView view, android.webkit.RenderProcessGoneDetail detail) {
                // Return true to handle the crash explicitly to avoid the app being killed
                return true;
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                if (url != null && (url.startsWith("http://") || url.startsWith("https://"))) {
                    Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                    startActivity(intent);
                    return true;
                }
                return false;
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, android.webkit.WebResourceRequest request) {
                String url = request.getUrl().toString();
                if (url != null && (url.startsWith("http://") || url.startsWith("https://"))) {
                    Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                    startActivity(intent);
                    return true;
                }
                return false;
            }
        });
        webView.setWebChromeClient(new WebChromeClient());
        webView.addJavascriptInterface(new AndroidAppInterface(), "AndroidApp");

        webView.loadUrl("file:///android_asset/index.html");
    }

    public void evaluateJavascriptString(String js) {
        mainHandler.post(() -> webView.evaluateJavascript(js, null));
    }

    public class AndroidAppInterface {
        private String toJsonString(PyObject obj) {
            if (obj == null) return "null";
            return jsonModule.callAttr("dumps", obj).toString();
        }

        @JavascriptInterface
        public String get_settings() {
            return toJsonString(api.callAttr("get_settings"));
        }

        @JavascriptInterface
        public String select_download_folder() {
             return toJsonString(api.callAttr("select_download_folder"));
        }

        @JavascriptInterface
        public String save_theme(String theme) {
            return toJsonString(api.callAttr("save_theme", theme));
        }

        @JavascriptInterface
        public String save_sponsorblock(boolean enabled) {
            return toJsonString(api.callAttr("save_sponsorblock", enabled));
        }

        @JavascriptInterface
        public String get_app_info() {
            return toJsonString(api.callAttr("get_app_info"));
        }

        @JavascriptInterface
        public String check_for_updates() {
            return toJsonString(api.callAttr("check_for_updates"));
        }

        @JavascriptInterface
        public String get_video_info(String url) {
            return toJsonString(api.callAttr("get_video_info", url));
        }

        @JavascriptInterface
        public String convert_audio(String url, String format_id) {
            return toJsonString(api.callAttr("convert_audio", url, format_id));
        }

        @JavascriptInterface
        public String download_direct(String url, String format_id) {
            return toJsonString(api.callAttr("download_direct", url, format_id));
        }

        @JavascriptInterface
        public String start_merge(String url, String format_id) {
            return toJsonString(api.callAttr("start_merge", url, format_id));
        }

        @JavascriptInterface
        public String download_multiple(String[] urls, String downloadType, String resolution, String playlistTitle, String playlistUrl) {
            return toJsonString(api.callAttr("download_multiple", urls, downloadType, resolution, playlistTitle, playlistUrl));
        }

        @JavascriptInterface
        public void executeAsync(String method, String callId, String jsonArgs) {
            if ("select_download_folder".equals(method)) {
                mainHandler.post(() -> {
                    pendingCallId = callId;
                    Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
                    startActivityForResult(i, FOLDER_PICKER_REQUEST_CODE);
                });
                return;
            }
            new Thread(() -> {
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
                    android.util.Log.e("JS-Bridge", "Error executing " + method + ": " + e.getMessage());
                    resultJson = "{\"error\": " + toJsonString(PyObject.fromJava(e.getMessage())) + "}";
                }

                final String finalJson = resultJson;
                mainHandler.post(() -> {
                    String js = "if(window.resolveNativeCall) { window.resolveNativeCall('" + callId + "', " + finalJson + "); }";
                    webView.evaluateJavascript(js, null);
                });
            }).start();
        }

        @JavascriptInterface
        public void open_url(String url) {
            Intent browserIntent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
            startActivity(browserIntent);
        }
        
        @JavascriptInterface
        public void show_toast(String text) {
            mainHandler.post(() -> Toast.makeText(MainActivity.this, text, Toast.LENGTH_SHORT).show());
        }

        @JavascriptInterface
        public void log(String tag, String message) {
            android.util.Log.d(tag, message);
        }

        @JavascriptInterface
        public void update_notification(String title, int progress, String message) {
            String checkConfig = api.callAttr("get_settings").callAttr("get", "backgroundDownloads", true).toString();
            if ("false".equals(checkConfig) || "False".equals(checkConfig)) return;

            if (android.os.Build.VERSION.SDK_INT >= 33) {
                if (androidx.core.content.ContextCompat.checkSelfPermission(MainActivity.this, android.Manifest.permission.POST_NOTIFICATIONS) != android.content.pm.PackageManager.PERMISSION_GRANTED) {
                    return;
                }
            }

            mainHandler.post(() -> {
                Intent serviceIntent = new Intent(MainActivity.this, DownloadForegroundService.class);
                if (progress >= 100 || progress < 0) {
                    serviceIntent.putExtra("stop", true);
                } else {
                    serviceIntent.putExtra("title", title);
                    serviceIntent.putExtra("progress", progress);
                    serviceIntent.putExtra("message", message);
                }
                try {
                    androidx.core.content.ContextCompat.startForegroundService(MainActivity.this, serviceIntent);
                } catch (Exception e) {}
            });
        }
    }

    private void checkPermissions() {
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.M) {
            java.util.List<String> permissionsNeeded = new java.util.ArrayList<>();
            
            if (android.os.Build.VERSION.SDK_INT >= 33) {
                // Android 13+ permissions
                permissionsNeeded.add(android.Manifest.permission.READ_MEDIA_VIDEO);
                permissionsNeeded.add(android.Manifest.permission.READ_MEDIA_AUDIO);
                permissionsNeeded.add(android.Manifest.permission.POST_NOTIFICATIONS);
            } else {
                // Legacy permissions
                permissionsNeeded.add(android.Manifest.permission.WRITE_EXTERNAL_STORAGE);
                permissionsNeeded.add(android.Manifest.permission.READ_EXTERNAL_STORAGE);
            }
            permissionsNeeded.add(android.Manifest.permission.INTERNET);

            java.util.List<String> listPermissionsNeeded = new java.util.ArrayList<>();
            for (String p : permissionsNeeded) {
                if (androidx.core.content.ContextCompat.checkSelfPermission(this, p) != android.content.pm.PackageManager.PERMISSION_GRANTED) {
                    listPermissionsNeeded.add(p);
                }
            }

            if (!listPermissionsNeeded.isEmpty()) {
                androidx.core.app.ActivityCompat.requestPermissions(this, listPermissionsNeeded.toArray(new String[0]), PERMISSION_REQUEST_CODE);
            }
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == PERMISSION_REQUEST_CODE) {
            boolean allGranted = true;
            for (int result : grantResults) {
                if (result != android.content.pm.PackageManager.PERMISSION_GRANTED) {
                    allGranted = false;
                    break;
                }
            }
            if (!allGranted) {
                Toast.makeText(this, "Permisos necesarios para descargar", Toast.LENGTH_LONG).show();
            }
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == FOLDER_PICKER_REQUEST_CODE) {
            String pathResult = null;
            if (resultCode == RESULT_OK && data != null) {
                Uri uri = data.getData();
                if (uri != null) {
                    final int takeFlags = data.getFlags() & (Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
                    try {
                        getContentResolver().takePersistableUriPermission(uri, takeFlags);
                    } catch (Exception e) {
                        e.printStackTrace();
                    }
                    
                    String docId = android.provider.DocumentsContract.getTreeDocumentId(uri);
                    if (docId != null && docId.startsWith("primary:")) {
                        pathResult = android.os.Environment.getExternalStorageDirectory().getAbsolutePath() + "/" + docId.substring(8);
                    } else {
                        Toast.makeText(this, "Por favor seleccione una carpeta en el almacenamiento interno principal", Toast.LENGTH_LONG).show();
                    }
                }
            }
            
            if (pendingCallId != null) {
                if (pathResult != null && !pathResult.isEmpty()) {
                    api.callAttr("save_download_folder", pathResult);
                    String jsonRes = "{\"success\":true,\"path\":\"" + pathResult.replace("\\", "\\\\").replace("\"", "\\\"") + "\"}";
                    String js = "if(window.resolveNativeCall) { window.resolveNativeCall('" + pendingCallId + "', " + jsonRes + "); }";
                    evaluateJavascriptString(js);
                } else {
                    String js = "if(window.resolveNativeCall) { window.resolveNativeCall('" + pendingCallId + "', {\"error\": \"Cancelado\"}); }";
                    evaluateJavascriptString(js);
                }
                pendingCallId = null;
            }
        }
    }
}
