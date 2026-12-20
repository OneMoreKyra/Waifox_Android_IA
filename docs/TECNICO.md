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

## Versiones y releases

Versionado semántico continuando la línea original (2.1.0): la siguiente es
2.2.0. `versionCode = major*10000 + minor*100 + patch` (2.2.0 → 20200),
siempre creciente; el 1 histórico de la 2.1.0 queda superado.

Proceso: actualizar `versionName`/`versionCode` en `app/build.gradle` y la
sección de `CHANGELOG.md` (para usuarios, sin tecnicismos), commit, y crear
el tag `vX.Y.Z`. El workflow `.github/workflows/release.yml` (lo pega Kyra,
sin permiso Workflows para Muse) verifica que el tag coincide con
`versionName`, compila `assembleRelease`, publica `WaiFox-vX.Y.Z.apk` y su
`.sha256` en GitHub Releases con las novedades del changelog.

Firma: sin secretos de keystore, el APK release va firmado con clave debug
(instalable para probar; no actualiza encima de una instalación con otra
firma). Para firma definitiva, Kyra añade los secretos
`WAIFOX_KEYSTORE_BASE64`, `WAIFOX_KEYSTORE_PASSWORD`, `WAIFOX_KEY_ALIAS` y
`WAIFOX_KEY_PASSWORD` en Settings → Secrets and variables → Actions; el
workflow y `app/build.gradle` ya los usan si existen. La clave nunca va al repo.
