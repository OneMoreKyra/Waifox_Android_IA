# Worker intermediario WaiFox
- `POST /report`: recibe errores de la app (version, plataforma, tipo y mensaje
  truncado), descarta cualquier otro campo, rate limit 3/min por IP, descarta
  duplicados identicos de la misma IP durante 5 min, guarda cada reporte como
  clave `report:*` en KV (TTL 90 dias, sin endpoint publico de lectura) y
  reenvia a Discord usando el secreto `DISCORD_WEBHOOK_URL`.
- `POST /ping` + `GET /stats`/`/count`: contador anonimo de videos descargados
  para el badge. Es aproximado: KV no incrementa de forma atomica (se reparte
  en shards para perder lo menos posible, pero puede contar de menos) y el
  ping no lleva autenticacion, asi que tambien se puede inflar. Cifra
  orientativa, no exacta. Rate limit 10/min por IP.
- `GET /announcements`: JSON `{message, min_version, updated_at}` para avisos
  en la app. El chequeo de actualizacion ya existe en la app; esto es solo avisos.
- El rate limit y el dedupe viven en memoria de cada instancia del Worker:
  no son globales ni sobreviven a un reinicio.
Despliegue: cuenta Cloudflare (correo de Muse), `wrangler deploy` (el binding
KV `COUNTER` ya va declarado en `wrangler.toml`),
`wrangler secret put DISCORD_WEBHOOK_URL` con un webhook NUEVO (el anterior
estaba en el APK distribuido: hay que borrarlo/rotarlo en Discord).

Desplegado: https://waifox-reports.sunna-140.workers.dev
