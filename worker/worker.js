// WaiFox intermediario: reportes de error + anuncios + contador de descargas.
// El webhook de Discord vive SOLO como secreto del Worker (DISCORD_WEBHOOK_URL),
// nunca en la app. Despliegue: ver worker/README.md
//
// Limitaciones conocidas (aceptadas, sin Durable Object):
// - KV no tiene incrementos atomicos: el contador se reparte en shards para
//   que los pings simultaneos casi nunca se pisen, pero sigue siendo
//   aproximado (puede contar de menos) y /ping no lleva autenticacion,
//   asi que tambien se puede inflar. Es una cifra orientativa para el badge.
// - El rate limit y el dedupe de reportes viven en memoria de cada instancia:
//   no son globales entre instancias ni sobreviven a un reinicio.
const ANNOUNCEMENTS = { message: "", min_version: null, updated_at: null };
const COUNTER_SHARDS = 8; // claves videos:0 .. videos:7 (+ "videos" legacy)
const REPORT_TTL_SECONDS = 90 * 24 * 3600;
const DEDUPE_WINDOW_MS = 5 * 60000;

const hits = new Map(); // rate limit basico por IP y endpoint (por instancia)
function limited(bucket, ip, max) {
  const now = Date.now(), win = 60000, key = bucket + ":" + ip;
  if (hits.size > 5000) // poda ocasional para que el mapa no crezca sin fin
    for (const [k, v] of hits) if (!v.some(t => now - t < win)) hits.delete(k);
  const arr = (hits.get(key) || []).filter(t => now - t < win);
  if (arr.length >= max) { hits.set(key, arr); return true; }
  arr.push(now); hits.set(key, arr); return false;
}

const recentReports = new Map(); // dedupe: IP + reporte identico -> timestamp
function isDuplicateReport(ip, clean) {
  const now = Date.now(), key = ip + ":" + JSON.stringify(clean);
  if (recentReports.size > 5000)
    for (const [k, t] of recentReports) if (now - t >= DEDUPE_WINDOW_MS) recentReports.delete(k);
  const prev = recentReports.get(key);
  if (prev !== undefined && now - prev < DEDUPE_WINDOW_MS) return true;
  recentReports.set(key, now); return false;
}

async function readCount(env) {
  if (!env.COUNTER) return 0;
  const keys = ["videos", ...Array.from({ length: COUNTER_SHARDS }, (_, i) => "videos:" + i)];
  const values = await Promise.all(keys.map(k => env.COUNTER.get(k)));
  return values.reduce((sum, v) => sum + (parseInt(v || "0", 10) || 0), 0);
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const ip = req.headers.get("CF-Connecting-IP") || "?";
    if (url.pathname === "/ping" && req.method === "POST") {
      if (limited("ping", ip, 10))
        return new Response("rate limited", { status: 429 });
      let n = 0;
      if (env.COUNTER) {
        // Shard al azar: dos pings simultaneos solo se pisan si caen en el
        // mismo shard (1/8 de las veces) en vez de siempre.
        const shard = "videos:" + Math.floor(Math.random() * COUNTER_SHARDS);
        n = (parseInt(await env.COUNTER.get(shard) || "0", 10) || 0) + 1;
        await env.COUNTER.put(shard, String(n));
        n = await readCount(env);
      }
      return Response.json({ ok: true, count: n });
    }
    if ((url.pathname === "/stats" || url.pathname === "/count") && req.method === "GET") {
      const n = await readCount(env);
      if (url.pathname === "/count") return new Response(String(n));
      return Response.json({ schemaVersion: 1, label: "videos descargados", message: String(n), color: "orange" });
    }
    if (url.pathname === "/announcements" && req.method === "GET")
      return Response.json(ANNOUNCEMENTS);
    if (url.pathname === "/report" && req.method === "POST") {
      if (limited("report", ip, 3))
        return new Response("rate limited", { status: 429 });
      let b; try { b = await req.json(); } catch { return new Response("bad json", { status: 400 }); } if (!b || typeof b !== "object") b = {};
      const clean = {
        app_version: String(b.app_version || "?").slice(0, 20),
        platform: String(b.platform || "android").slice(0, 20),
        android_version: String(b.android_version || "?").slice(0, 20),
        error_type: String(b.error_type || "?").slice(0, 80),
        error_message: String(b.error_message || "").slice(0, 500),
      }; // cualquier otro campo (titulo, URL) se descarta a proposito
      // Mismo reporte de la misma IP en 5 min: se confirma pero no se
      // vuelve a guardar ni a mandar a Discord.
      if (isDuplicateReport(ip, clean))
        return Response.json({ ok: true, deduped: true });
      if (env.COUNTER) {
        // Una clave por reporte (con TTL de 90 dias) en vez de una lista
        // compartida: sin leer-modificar-escribir, ningun reporte simultaneo
        // pisa a otro. Sin endpoint publico de lectura; se revisan listando
        // las claves report:* en KV.
        try {
          const key = "report:" + new Date().toISOString() + ":" + crypto.randomUUID();
          await env.COUNTER.put(key,
            JSON.stringify({ timestamp: new Date().toISOString(), ...clean }),
            { expirationTtl: REPORT_TTL_SECONDS });
        } catch { /* si KV falla, el reporte sigue a Discord igual */ }
      }
      if (env.DISCORD_WEBHOOK_URL) {
        await fetch(env.DISCORD_WEBHOOK_URL, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ embeds: [{ title: "Error WaiFox Android", color: 15158332,
            fields: Object.entries(clean).map(([name, value]) => ({ name, value: value || "-", inline: true })),
            timestamp: new Date().toISOString() }] }),
        });
      }
      return Response.json({ ok: true });
    }
    return new Response("not found", { status: 404 });
  }
};
