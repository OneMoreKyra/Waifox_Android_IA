# Worker intermediario WaiFox
- `POST /report`: recibe errores de la app (version, plataforma, tipo y mensaje
  truncado), descarta cualquier otro campo, rate limit 10/min por IP y reenvia
  a Discord usando el secreto `DISCORD_WEBHOOK_URL`.
- `GET /announcements`: JSON `{message, min_version, updated_at}` para avisos
  en la app. El chequeo de actualizacion ya existe en la app; esto es solo avisos.
Despliegue: cuenta Cloudflare (correo de Muse), `wrangler deploy`,
`wrangler secret put DISCORD_WEBHOOK_URL` con un webhook NUEVO (el anterior
estaba en el APK distribuido: hay que borrarlo/rotarlo en Discord).

Desplegado: https://waifox-reports.sunna-140.workers.dev
