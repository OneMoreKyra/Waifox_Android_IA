// WaiFox intermediario: reportes de error + anuncios.
// El webhook de Discord vive SOLO como secreto del Worker (DISCORD_WEBHOOK_URL),
// nunca en la app. Despliegue: ver worker/README.md
const ANNOUNCEMENTS = { message: "", min_version: null, updated_at: null };
const hits = new Map(); // rate limit basico por IP (por instancia)
function limited(ip) {
  const now = Date.now(), win = 60000, max = 10;
  const arr = (hits.get(ip) || []).filter(t => now - t < win);
  if (arr.length >= max) return true;
  arr.push(now); hits.set(ip, arr); return false;
}
export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    if (url.pathname === "/ping" && req.method === "POST") {
      if (limited(req.headers.get("CF-Connecting-IP") || "?"))
        return new Response("rate limited", { status: 429 });
      let n = 0;
      if (env.COUNTER) {
        n = parseInt(await env.COUNTER.get("videos") || "0", 10) + 1;
        await env.COUNTER.put("videos", String(n));
      }
      return Response.json({ ok: true, count: n });
    }
    if ((url.pathname === "/stats" || url.pathname === "/count") && req.method === "GET") {
      const n = env.COUNTER ? parseInt(await env.COUNTER.get("videos") || "0", 10) : 0;
      if (url.pathname === "/count") return new Response(String(n));
      return Response.json({ schemaVersion: 1, label: "videos descargados", message: String(n), color: "orange" });
    }
    if (url.pathname === "/announcements" && req.method === "GET")
      return Response.json(ANNOUNCEMENTS);
    if (url.pathname === "/report" && req.method === "POST") {
      if (limited(req.headers.get("CF-Connecting-IP") || "?"))
        return new Response("rate limited", { status: 429 });
      let b; try { b = await req.json(); } catch { return new Response("bad json", { status: 400 }); }
      const clean = {
        app_version: String(b.app_version || "?").slice(0, 20),
        platform: String(b.platform || "android").slice(0, 20),
        android_version: String(b.android_version || "?").slice(0, 20),
        error_type: String(b.error_type || "?").slice(0, 80),
        error_message: String(b.error_message || "").slice(0, 500),
      }; // cualquier otro campo (titulo, URL) se descarta a proposito
      if (env.COUNTER) {
        // Guarda los ultimos 50 reportes para poder revisarlos despues.
        // Solo campos limpios + fecha; sin endpoint publico de lectura.
        try {
          const prev = JSON.parse(await env.COUNTER.get("reports") || "[]");
          const list = Array.isArray(prev) ? prev : [];
          list.push({ timestamp: new Date().toISOString(), ...clean });
          await env.COUNTER.put("reports", JSON.stringify(list.slice(-50)));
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
