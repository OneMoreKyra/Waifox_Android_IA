# WaiFox Android (IA)

Fork de WaiFox Android mantenido principalmente por Muse (IA), con el visto
bueno de Kyra (OneMoreKyra). El repo original sigue siendo de Kyra; este es el
de trabajo libre. Mientras Kyra prueba, este repo se mantiene privado.

Descargador de video/audio multiplataforma: Java + WebView, Python con
Chaquopy, yt-dlp como librería y FFmpegKit.

## Privacidad: reportes de error

La app envía **siempre** reportes de error a un Worker intermediario
(`worker/`): versión de la app, plataforma y tipo/mensaje de error truncado.
**No** se envía título ni URL de ninguna descarga. El Worker reenvía el
reporte a Discord; ningún secreto va dentro de la app. La versión anterior
reportaba cada descarga a un webhook incrustado en el APK: eso se eliminó y
ese webhook debe borrarse/rotarse en Discord.

Avisos: la app puede consultar `GET /announcements` del Worker. El chequeo de
actualización ya existía en la app y no se reconstruyó.

## Compilar

Requiere JDK 17 y Android SDK (compileSdk 34). Falta el `gradlew` de Linux
(solo venía `gradlew.bat`) y el `gradle-wrapper.jar`: generar con
`gradle wrapper` o usar el workflow de CI (`.github/workflows/build.yml`,
APK debug sin firmar; la firma de release la hace Kyra fuera del repo).

Pendiente conocido: iconos `mipmap-*` y `assets/Logo.png` no están en este
árbol (binarios); hay que copiarlos del repo original antes de compilar.
FFmpeg ya no va duplicado en assets/jniLibs: se usa FFmpegKit de Maven.

## Licencia

Apache-2.0 (ver LICENSE), con la salvedad de las obligaciones GPL de
componentes FFmpeg/ffmpeg-kit que se distribuyan en el APK.
