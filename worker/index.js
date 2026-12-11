const headers = {
  'Cache-Control': 'no-store',
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'same-origin',
  'Content-Security-Policy': "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'self'"
};
const json = (body, status = 200) => Response.json(body, { status, headers });

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== '/api/workspace') {
      const file = assets[url.pathname];
      if (!file || !['HEAD', 'GET'].includes(request.method)) return new Response('Page not found', { status: 404, headers });
      const body = env.homeSignIn && file.type.startsWith('text/html')
        ? file.body.replace('<body','<body data-home-sign-in')
        : file.body;
      return new Response(request.method === 'HEAD' ? null : body, { headers: { ...headers, 'Content-Type': file.type } });
    }
    try {
      if (request.method === 'GET') {
        const row = await env.DB.prepare('SELECT revision, payload FROM rollout_workspace WHERE id = 1').first();
        return json(row ? { revision: row.revision, data: JSON.parse(row.payload) } : { revision: 0, data: null });
      }
      if (request.method !== 'PUT') return json({ message: 'Method not allowed.' }, 405);
      if (request.headers.get('Origin') !== url.origin || !request.headers.get('Content-Type')?.startsWith('application/json')) {
        return json({ message: 'Request denied.' }, 403);
      }
      const raw = await request.text();
      if (new TextEncoder().encode(raw).length > 1800000) return json({ message: 'The workspace has reached its storage limit.' }, 413);
      let body;
      try { body = JSON.parse(raw); } catch { return json({ message: 'Invalid data.' }, 400); }
      const { revision, data } = body ?? {};
      if (!Number.isSafeInteger(revision) || revision < 0 || !data || !Array.isArray(data.hosts) ||
          !Array.isArray(data.runs) || !Array.isArray(data.history) || !Array.isArray(data.guide)) {
        return json({ message: 'Invalid workspace format.' }, 400);
      }
      if (revision !== 0) {
        const saved=await env.DB.prepare('SELECT revision, payload FROM rollout_workspace WHERE id = 1').first();
        if (saved?.revision===revision) {
          const supplied=new Map(data.hosts.map(host=>[host?.id,host]));
          const previous=JSON.parse(saved.payload).hosts;
          if (previous.some(host=>!supplied.has(host.id))) {
            return json({message:'Remove hosts through the agent removal workflow.'},409);
          }
          if (previous.some(host=>host.os!==supplied.get(host.id).os && env.isRemoving(host.id))) {
            return json({message:'Cannot change the operating system of a host being removed.'},409);
          }
        }
      }
      const statement = revision === 0
        ? env.DB.prepare('INSERT INTO rollout_workspace (id, revision, payload) VALUES (1, 1, ?) ON CONFLICT(id) DO NOTHING').bind(JSON.stringify(data))
        : env.DB.prepare('UPDATE rollout_workspace SET revision = revision + 1, payload = ? WHERE id = 1 AND revision = ?').bind(JSON.stringify(data), revision);
      const result = await statement.run();
      if (!result.meta.changes) return json({ message: 'The workspace changed in another tab. Close the form and reload before trying again.' }, 409);
      return json({ revision: revision + 1 });
    } catch (error) {
      console.error('Workspace database request failed', error.message);
      return json({ message: 'Could not access the workspace database.' }, 503);
    }
  }
};
