import {createHash, randomBytes, scrypt, scryptSync, timingSafeEqual} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {promisify} from 'node:util';

const derive = promisify(scrypt);
const sessionLifetime = 12 * 60 * 60_000;
const linkLifetime = 15 * 60_000;
const maxFormBytes = 4096;
const token = () => randomBytes(32).toString('base64url');
const digest = value => createHash('sha256').update(value).digest();
const noStore = {'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer'};
const escape = value => value.replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[char]);

function returnPath(value, origin) {
  if (!value?.startsWith('/') || value.startsWith('//') || /[\\\x00-\x1f\x7f]/.test(value)) return '/';
  const url = new URL(value,origin);
  return url.origin===origin && !url.pathname.startsWith('//') && !['/login','/logout'].includes(url.pathname) ? url.pathname+url.search : '/';
}

function redirect(res, location, cookie) {
  return res.writeHead(303,{...noStore,Location:location,...(cookie?{'Set-Cookie':cookie}:{})}).end();
}

function loginPage(req,res,status,next,message='',showForm=true) {
  const page = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in · Patchplan</title><style>
:root{color-scheme:light dark;font:16px system-ui;--text:#17283a;--surface:#fff;--bg:#f4f7fa;--border:#d6e0e9;--brand:#126b62;--error:#a63350}
@media(prefers-color-scheme:dark){:root{--text:#f0f4f9;--surface:#192733;--bg:#101923;--border:#3a4b5c;--brand:#25695f;--error:#ffb5c8}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);min-height:100vh;display:grid;place-items:center;padding:1.25rem}
main{width:min(100%,26rem);background:var(--surface);border:1px solid var(--border);border-radius:1rem;padding:clamp(1.25rem,5vw,2rem)}
.brand{font-weight:750;margin:0}h1{font-size:1.65rem;margin:1.1rem 0}label{display:block;font-weight:600;margin:.9rem 0}
input,button{display:block;width:100%;font:inherit;border:1px solid var(--border);border-radius:.5rem;padding:.7rem;line-height:1.25}
input{margin-top:.35rem;background:var(--surface);color:inherit}button{margin-top:1.25rem;background:var(--brand);color:#fff;font-weight:650;cursor:pointer}
:focus-visible{outline:2px solid currentColor;outline-offset:3px}.message{color:var(--error)}
</style></head><body><main><p class="brand">Patchplan</p><h1>Sign in</h1>
${message?'<p class="message" role="alert">'+escape(message)+'</p>':''}
${showForm?`<form method="post" action="/login"><input type="hidden" name="next" value="${escape(next)}">
<label>Username<input name="username" autocomplete="username" required maxlength="64"></label>
<label>Password<input type="password" name="password" autocomplete="current-password" required maxlength="512"></label>
<button type="submit">Sign in</button></form>`:''}</main></body></html>`;
  // A native form needs its same-origin Origin header for the POST check.
  return res.writeHead(status,{...noStore,'Referrer-Policy':'same-origin','Content-Type':'text/html; charset=utf-8',
    'Content-Security-Policy':"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    ...(status===429?{'Retry-After':'60'}:{})}).end(req.method==='HEAD'?undefined:page);
}

async function readForm(req) {
  if (Number(req.headers['content-length'])>maxFormBytes) { req.resume(); return null; }
  let size = 0;
  const chunks = [];
  for await (const chunk of req.iterator({destroyOnReturn:false})) {
    size += chunk.length;
    if (size>maxFormBytes) { req.resume(); return null; }
    chunks.push(chunk);
  }
  return new URLSearchParams(Buffer.concat(chunks).toString('utf8'));
}

export function homeLogin(config = process.env) {
  const username = config.PATCHPLAN_HOME_USERNAME || 'admin';
  function allowsOrigin(origin) {
    const url = new URL(origin);
    return url.protocol==='https:' || config.PATCHPLAN_HOME_ALLOW_HTTP==='true' ||
      ['localhost','127.0.0.1','[::1]'].includes(url.hostname);
  }
  let password;
  let configurationError;
  try {
    password = config.PATCHPLAN_HOME_PASSWORD_FILE
      ? readFileSync(config.PATCHPLAN_HOME_PASSWORD_FILE,'utf8').replace(/\r?\n$/,'')
      : config.PATCHPLAN_HOME_PASSWORD || '';
    if (!/^[a-zA-Z0-9._-]{1,64}$/.test(username)) {
      configurationError = 'Use 1–64 letters, numbers, dots, hyphens or underscores for PATCHPLAN_HOME_USERNAME.';
    } else if (password.length<12 || Buffer.byteLength(password)>512) {
      configurationError = 'Set PATCHPLAN_HOME_PASSWORD or PATCHPLAN_HOME_PASSWORD_FILE with a password of at least 12 characters and at most 512 bytes.';
    }
  } catch {
    configurationError = 'Check that the container can read PATCHPLAN_HOME_PASSWORD_FILE.';
  }
  const salt = randomBytes(16);
  const proof = configurationError ? null : scryptSync(password,salt,32);
  password = undefined;
  const usernameProof = digest(username);
  const sessions = new Map();
  let attempts = [];
  let pending = 0;

  const cookieName = origin => origin.startsWith('https://')?'__Host-patchplan-session':'patchplan-session';
  const cookie = (origin,value,maxAge) => cookieName(origin)+'='+value+
    '; Max-Age='+maxAge+'; Path=/; HttpOnly; SameSite=Strict'+(origin.startsWith('https://')?'; Secure':'');
  function session(req,origin) {
    const prefix = cookieName(origin)+'=';
    const id = (req.headers.cookie || '').split(';').map(part=>part.trim()).find(part=>part.startsWith(prefix))?.slice(prefix.length);
    const entry = sessions.get(id);
    return entry?.origin===origin && entry.expires>Date.now() ? entry : undefined;
  }
  function bootstrapTicket(entry, fresh = false) {
    if (!entry || !entry.origin.startsWith('https://')) return undefined;
    const now = Date.now();
    const links = (entry.bootstrapLinks ?? []).filter(link=>link.expires>now);
    entry.bootstrapLinks = links;
    if (!fresh && links.length) return links.at(-1).value;
    if (links.length>=16) links.shift();
    const value = token();
    links.push({value,expires:Math.min(entry.expires,now+linkLifetime)});
    return value;
  }
  function acceptsBootstrap(value,origin) {
    if (!/^[A-Za-z0-9_-]{43}$/.test(value || '')) return false;
    const now = Date.now();
    return [...sessions.values()].some(entry=>entry.origin===origin && entry.expires>now &&
      entry.bootstrapLinks?.some(link=>link.expires>now && link.value===value));
  }
  async function handle(req,res,url,origin) {
    if (url.pathname==='/logout') {
      if (req.method!=='POST' || req.headers.origin!==origin) return loginPage(req,res,403,'/','Invalid sign-out request.',false);
      const entry = session(req,origin);
      if (entry) sessions.delete(entry.id);
      return redirect(res,'/login',cookie(origin,'',0));
    }
    if (!['GET','HEAD','POST'].includes(req.method)) return loginPage(req,res,405,'/','Method not allowed.',false);
    if (configurationError) return loginPage(req,res,503,'/','Home sign-in is unavailable. Check the Patchplan container configuration and logs.',false);
    if (req.method!=='POST') {
      const next = returnPath(url.searchParams.get('next'),origin);
      if (session(req,origin)) return redirect(res,next);
      return loginPage(req,res,200,next);
    }
    if (req.headers.origin!==origin || !req.headers['content-type']?.startsWith('application/x-www-form-urlencoded')) {
      return loginPage(req,res,403,'/','Invalid sign-in request.',false);
    }
    const form = await readForm(req);
    if (!form) return loginPage(req,res,413,'/','Sign-in request is too large.');
    const next = returnPath(form.get('next'),origin);
    const user = form.get('username') || '', submitted = form.get('password') || '';
    const now = Date.now();
    attempts = attempts.filter(time=>now-time<60_000);
    if (pending>=2 || attempts.length>=8) return loginPage(req,res,429,next,'Too many sign-in attempts. Try again in a minute.');
    attempts.push(now);
    if (Buffer.byteLength(submitted)>512) return loginPage(req,res,401,next,'Invalid username or password.');
    pending++;
    let valid;
    try {
      const match = timingSafeEqual(await derive(submitted,salt,32),proof);
      valid = timingSafeEqual(digest(user),usernameProof) && match;
    } finally { pending--; }
    if (!valid) return loginPage(req,res,401,next,'Invalid username or password.');
    attempts = [];
    const previous = session(req,origin);
    if (previous) sessions.delete(previous.id);
    for (const [id,entry] of sessions) if (entry.expires<=now) sessions.delete(id);
    while (sessions.size>=128) sessions.delete(sessions.keys().next().value);
    const id = token();
    sessions.set(id,{id,origin,principal:{id:username,role:'admin'},expires:now+sessionLifetime});
    return redirect(res,next,cookie(origin,id,sessionLifetime/1000));
  }
  return {configurationError, allowsOrigin, session, bootstrapTicket, acceptsBootstrap, handle};
}
