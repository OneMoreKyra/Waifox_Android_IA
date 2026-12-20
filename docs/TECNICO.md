# Notas técnicas — WaiFox Android (IA)

Fork de trabajo mantenido principalmente por Muse (IA), con el visto bueno
de Kyra (OneMoreKyra). El repo original sigue siendo de Kyra.

Stack: Java + WebView (UI en `assets/index.html`), Python con Chaquopy
(`main.py`), yt-dlp como librería y puente a FFmpegKit (Maven). FFmpeg ya no
va duplicado en assets/jniLibs.

## Reportes de error

La app envía siempre reportes de error a un Worker intermediario (`worker/`):
versión de la app, plataforma y tipo/mensaje de error truncado. No se envía
título ni URL de ninguna descarga. El Worker reenvía a Discord con el webhook
como secreto de entorno; ningún secreto va dentro de la app. La versión
anterior reportaba cada descarga a un webhook incrustado en el APK: se eliminó
del código; ese webhook debe borrarse/rotarse en Discord (pendiente de Kyra).

Avisos: `GET /announcements` del Worker. El chequeo de actualización ya
existía en la app y no se reconstruyó. `REPORT_ENDPOINT` sigue siendo
placeholder hasta desplegar el Worker.

## Compilar

JDK 17, Android SDK compileSdk 34, Gradle 8.4 (AGP 8.1.1, Chaquopy 16.0.0).
Faltan `gradlew` y `gradle-wrapper.jar` (binario, no subible por la API):
el CI debe usar Gradle 8.4 del runner (setup-gradle) o generar el wrapper.
Workflow: `.github/workflows/build.yml` (lo mantiene Kyra; la app de GitHub
de Muse no tiene permiso Workflows). APK debug sin firmar; la firma de
release la hace Kyra fuera del repo.

Iconos: vectoriales temporales (`res/drawable/ic_launcher.xml` + adaptive
icon en `mipmap-anydpi-v26`); el arte original (mipmap PNG, Logo.png) sigue
pendiente de recuperar del repo original. Github.png se sustituyó por SVG
inline en index.html.

Pendientes de seguridad: lista blanca de métodos `executeAsync`,
`usesCleartextTraffic`.

## Licencia

Apache-2.0 (ver LICENSE), con la salvedad de las obligaciones GPL de
componentes FFmpeg/ffmpeg-kit que se distribuyan en el APK.
