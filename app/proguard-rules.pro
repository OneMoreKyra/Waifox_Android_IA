# Reglas R8 de WaiFox (minify activado en release)
# Python (Chaquopy) llama a Java por reflexion con nombres literales:
# activity.evaluateJavascriptString(...), activity.getFilesDir(), etc.
-keep class com.WaiFox.OneMoreKyra.MainActivity { <init>(...); public *; }
-keep class com.WaiFox.OneMoreKyra.DownloadForegroundService { <init>(...); *; }
# Puente JS de la WebView: los nombres de metodo son la API que usa index.html
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
# Chaquopy y FFmpegKit se invocan desde Python por nombre de clase/metodo
# (com.arthenica.ffmpegkit.FFmpegKit.executeWithArguments, ReturnCode, ...)
-keep class com.chaquo.python.** { *; }
-keep class com.arthenica.ffmpegkit.** { *; }
-keepattributes Signature, *Annotation*, EnclosingMethod, InnerClasses
-dontwarn com.chaquo.python.**
