import { timeZone } from './timezone.mjs';
import { windowsInventory } from './windows-central.mjs';
import { scanPackageEvidence } from './trivy-central.mjs';
import { existsSync, readFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import worker from './dist/server/index.js';
import { scheduler, InputError } from './schedule.mjs';
import { reports } from './reports.mjs';
import { demoApi } from './demo.mjs';
import { windowsAgentArtifact, agentBootstrap, agentBundle, agentRuntime, goAgentBinary, goAgentManifest, downloadProxyContext, matchesHostAddress } from './agent-download.mjs';
import { security, securityMode } from './security.mjs';
import { homeLogin } from './home-login.mjs';

process.umask(0o077);
const version=JSON.parse(readFileSync(new URL('./package.json',import.meta.url),'utf8')).version;
console.log(`Starting Patchplan v${version}.`);
const mode = securityMode(process.env.PATCHPLAN_SECURITY_MODE);
console.log(`Patchplan security mode: ${mode}.`);
const maxBodyBytes = 1_800_000;
const configuredOrigins = new Map();
for (const value of (process.env.PATCHPLAN_ORIGIN || process.env.PATCHMON_ORIGIN || '').split(',').map(value => value.trim()).filter(Boolean)) {
  const url = new URL(value);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.href !== url.origin + '/') {
    throw new Error('PATCHPLAN_ORIGIN must contain HTTP(S) origins without paths.');
  }
  if (configuredOrigins.has(url.host) && configuredOrigins.get(url.host) !== url.origin) {
    throw new Error('Each host and port in PATCHPLAN_ORIGIN may use only one protocol.');
  }
  configuredOrigins.set(url.host, url.origin);
}

const dataDirectory = process.env.PATCHPLAN_DATA_DIR || process.env.PATCHMON_DATA_DIR || '/data';
const currentDatabase = join(dataDirectory, 'patchplan.sqlite');
const previousDatabase = join(dataDirectory, 'patchmon.sqlite');
const databaseFile = !existsSync(currentDatabase) && existsSync(previousDatabase) ? previousDatabase : currentDatabase;
const db = new DatabaseSync(databaseFile);
db.exec('PRAGMA busy_timeout = 5000; PRAGMA journal_mode = WAL;');
if (!db.prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rollout_workspace'").get()) {
  const migration = readFileSync(new URL('./drizzle/0000_workspace.sql', import.meta.url), 'utf8');
  db.exec(migration.replace('CREATE TABLE ', 'CREATE TABLE IF NOT EXISTS '));
}

const access=security(db);
const home = access.enterprise ? null : homeLogin();
if (access.enterprise && (!configuredOrigins.size || [...configuredOrigins.values()].some(origin=>!origin.startsWith('https://')))) {
  throw new Error('Enterprise mode requires explicit HTTPS origins.');
}
const agentOrigin = process.env.PATCHPLAN_AGENT_ORIGIN?.trim() || '';
if (agentOrigin && (!/^https?:\/\/(?:[a-z0-9.-]+|\[[a-f0-9:]+\])(?::\d+)?$/i.test(agentOrigin) ||
    ![...configuredOrigins.values()].includes(agentOrigin))) {
  throw new Error('PATCHPLAN_AGENT_ORIGIN must match one of the PATCHPLAN_ORIGIN values.');
}

const downloadProxy = downloadProxyContext(process.env.PATCHPLAN_AGENT_TRUSTED_PROXIES);
const schedule = scheduler(db,Date.now,{enterprise:access.enterprise,agentRelease:version,
  autoUpdate:process.env.PATCHPLAN_AGENT_AUTO_UPDATE==='true',runtimeBundle:agentRuntime,goRuntimeBundle:goAgentManifest,windowsRuntimeArtifact:windowsAgentArtifact,centralTrivy:true});
const trivyPending = new Set();
async function scanNextTrivy(platform) {
  if (trivyPending.has(platform)) return;
  const job = schedule.nextTrivy(platform);
  if (!job) return;
  trivyPending.add(platform);
  const started=Date.now();
  try {
    let report;
    let windows=false;
    try {
      const evidence=JSON.parse(job.payload);
      windows=evidence.platform==='windows';
      report = windows ? windowsInventory(evidence) : await scanPackageEvidence(evidence,
        process.env.PATCHPLAN_TRIVY_BINARY || '/usr/local/bin/trivy',join(dataDirectory,'trivy'));
    } catch (error) {
      console.error('Trivy evidence processing failed:',error.message);
      report={status:'failed',total:0,findings:[],source:'central',packages:0,
        platform:windows?'windows':undefined, reason:windows?'Windows application inventory could not be processed.':'Central Trivy could not process the collected package inventory.'};
    }
    report.queueWaitMs=Math.max(0,started-job.evidenceReceived);
    report.scanDurationMs=Date.now()-started;
    try { schedule.saveTrivy(job.host,job.id,report); }
    catch (error) {
      if (error.status===409) console.info('Trivy result discarded because its scan was cancelled or replaced.');
      else throw error;
    }
  } finally { trivyPending.delete(platform); }
}

const reporting = reports(db,schedule.reportInventory,process.env,Date.now,{requireTls:access.enterprise});
const sendDueReports = () => reporting.tick().catch(error=>console.error('Reporting:',error.message));
const clock = setInterval(() => {
  sendDueReports();
  for (const platform of ['linux','windows']) {
    scanNextTrivy(platform).catch(error=>console.error('Central scan:',error.message));
  }
  try { schedule.tick(); }
  catch (error) { console.error('Scheduler:', error.message); }
}, 10_000);
clock.unref();

const env = { homeSignIn:Boolean(home), isRemoving: id=>Boolean(db.prepare('SELECT 1 FROM host_removal WHERE host=?').get(id)), DB: {
  prepare(sql) {
    const statement = db.prepare(sql);
    return {
      async first() { return statement.get() ?? null; },
      bind(...values) {
        return {
          async run() { return { meta: { changes: statement.run(...values).changes } }; }
        };
      }
    };
  }
} };

function fail(res, status, message, code) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify({message,code}));
}

const downloadDenials = {
  proxy_not_trusted:'The immediate proxy IP is not in PATCHPLAN_AGENT_TRUSTED_PROXIES.',
  proxy_https_header_invalid:'The trusted proxy must send X-Forwarded-Proto: https.',
  proxy_client_ip_invalid:'The trusted proxy must send a valid client IP as the last X-Forwarded-For entry.',
  host_source_mismatch:'The client IP does not match the registered host IP or DNS address.',
  host_address_changed:'The registered host address changed during the request.'
};

function denyHomeDownload(res,code,peer,source) {
  console.warn('Patchplan agent download denied',JSON.stringify({code,proxyPeer:peer || undefined,clientIp:source}));
  return fail(res,403,downloadDenials[code],code);
}

function respond(res,result,{ demo = false } = {}) {
  const headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'};
  if (Buffer.isBuffer(result)) {
    const filename=demo?'patchplan-demo-report.pdf':'patchplan-report.pdf';
    return res.writeHead(200,{...headers,'Content-Type':'application/pdf',
      'Content-Disposition':'attachment; filename="'+filename+'"'}).end(result);
  }
  return res.writeHead(200,{...headers,'Content-Type':'application/json; charset=utf-8'}).end(JSON.stringify(result));
}

const server = createServer({ headersTimeout:15_000, requestTimeout:45_000, maxHeaderSize:16_384 },async (req, res) => {
  try {
    if (req.url === '/healthz' && ['GET', 'HEAD'].includes(req.method)) {
      db.prepare('SELECT revision FROM rollout_workspace LIMIT 1').get();
      res.writeHead(204, { 'Cache-Control': 'no-store' }).end();
      return;
    }
    const requestHost = req.headers.host ?? '';
    if (!/^(?:[a-z0-9.-]+|\[[a-f0-9:]+\])(?::\d{1,5})?$/i.test(requestHost)) {
      return fail(res, 400, 'Invalid Host header.');
    }
    const key = requestHost.toLowerCase();
    let origin = configuredOrigins.get(key);
    if (!configuredOrigins.size) {
      const host = new URL('http://' + key);
      if (['127.0.0.1', 'localhost', '[::1]'].includes(host.hostname)) origin = host.origin;
    }
    if (!origin) return fail(res, 421, 'The request host does not match the configured workspace address.');
    if (!req.url?.startsWith('/') || req.url.startsWith('//') || req.url.includes('\\')) {
      return fail(res, 400, 'Invalid path.');
    }
    const url = new URL(req.url, origin);
    if (url.pathname !== req.url.split('?')[0]) return fail(res, 400, 'Invalid path.');
    const linuxBootstrap = url.pathname==='/api/schedule/agent-bootstrap/Get-PatchplanAgent.sh';
    const bootstrapLink = home && linuxBootstrap && req.method==='GET' && home.acceptsBootstrap(url.searchParams.get('ticket'),origin);
    const isSchedule = /^\/api\/(schedule|runner)(\/|$)/.test(url.pathname);
    const isDownload = url.pathname==='/api/runner/download';
    const isGoBinaryDownload = url.pathname==='/api/runner/go-binary';
    const isGoStage = url.pathname==='/api/runner/go-stage';
    const isRunner = isDownload || isGoBinaryDownload || isGoStage || ['/api/runner/poll','/api/runner/report','/api/runner/enroll'].includes(url.pathname);
    if (home && !isRunner) {
      if (!home.allowsOrigin(origin)) return fail(res,403,'Home console access requires HTTPS outside loopback.');
      if (['/login','/logout'].includes(url.pathname)) return await home.handle(req,res,url,origin);
    }
    const isReport = /^\/api\/reports(\/|$)/.test(url.pathname);
    let fingerprint='', principal, auditSubject='', session;
    if (isRunner) {
      if (req.method!=='POST') return fail(res,405,'Method not allowed.');
      fingerprint=access.agent(req.headers,origin);
      if ((isDownload || isGoBinaryDownload || isGoStage) && !origin.startsWith('https://')) return fail(res,403,'Agent runtime operations require HTTPS.','agent_https_required');
      const needsEnrollment = url.pathname.endsWith('/enroll') || (isDownload && access.enterprise);
      const pattern=needsEnrollment ? /^Bearer enroll-[a-f0-9]{64}$/ : /^Bearer [a-f0-9]{64}$/;
      if (!pattern.test(req.headers.authorization ?? '')) return fail(res,401,'Invalid agent credentials.');
    } else if (!bootstrapLink) {
      if (home) {
        session = home.session(req,origin);
        if (!session) {
          if (['GET','HEAD'].includes(req.method) && !url.pathname.startsWith('/api/')) {
            return res.writeHead(303,{'Cache-Control':'no-store',Location:'/login?next='+encodeURIComponent(url.pathname+url.search)}).end();
          }
          if (linuxBootstrap && req.method==='GET') {
            return fail(res,401,'Copy a fresh Linux installation command from the signed-in Patchplan console.',
              'linux_bootstrap_ticket_required');
          }
          return fail(res,401,'Sign in to Patchplan.');
        }
        principal = session.principal;
      } else {
        principal = access.user(req.headers,origin);
      }
      if (!['GET','HEAD'].includes(req.method)) {
        res.once('finish',()=>{
          try { access.record(principal,req.method,url.pathname,res.statusCode,auditSubject); }
          catch (error) { console.error('Audit write failed:',error.message); }
        });
      }
      access.authorize(principal,req.method,url.pathname);
    }
    if (url.pathname==='/workspace-timezone.js' && req.method==='GET') {
      return res.writeHead(200,{'Content-Type':'text/javascript; charset=utf-8','Cache-Control':'no-store',
        'X-Content-Type-Options':'nosniff'}).end('export const timeZone = '+JSON.stringify(timeZone)+';');
    }
    if (url.pathname==='/api/security' && req.method==='GET') return respond(res,{version,mode:access.mode,
      enterprise:access.enterprise,role:principal.role,agentOrigin:agentOrigin || (access.enterprise ? null : origin),
      linuxBootstrapTicket:home?.bootstrapTicket(session)});
    if (home && url.pathname==='/api/schedule/linux-bootstrap-ticket' && req.method==='POST') {
      if (principal.role!=='admin' || req.headers.origin!==origin) return fail(res,403,'Request denied.');
      const ticket = home.bootstrapTicket(session,true);
      if (!ticket) return fail(res,403,'Linux bootstrap links require an HTTPS console.');
      return respond(res,{ticket});
    }
    if ((linuxBootstrap || url.pathname==='/api/schedule/agent-bootstrap') && req.method==='GET') {
      if (!bootstrapLink && principal.role!=='admin') return fail(res,403,'Administrator access is required.');
      const channel = linuxBootstrap ? 'linux' : url.searchParams.get('channel');
      const {filename,body} = agentBootstrap(channel,agentOrigin || (access.enterprise ? null : origin));
      return res.writeHead(200,{'Content-Type':'application/octet-stream','Cache-Control':'no-store',
        'Content-Disposition':'attachment; filename="'+filename+'"','X-Content-Type-Options':'nosniff'}).end(body);
    }
    if (url.pathname==='/api/security/audit' && req.method==='GET') return respond(res,{events:access.history()});
    if (url.pathname.startsWith('/api/demo/')) {
      return respond(res,await demoApi(url.pathname,req.method,url.searchParams),{demo:true});
    }
    const bodyLimit = url.pathname === '/api/runner/poll' ? 1024 * 1024 : isDownload || isGoBinaryDownload ? 1024 : isRunner ? 64 * 1024 : maxBodyBytes;
    let body;
    if ((req.method === 'POST' && (isSchedule || isReport)) || (req.method === 'PUT' && url.pathname === '/api/workspace')) {
      if ((!isRunner && req.headers.origin !== origin) || (isRunner && req.headers.origin) || !req.headers['content-type']?.startsWith('application/json')) {
        return fail(res, 403, 'Request denied.');
      }
      if (Number(req.headers['content-length']) > bodyLimit) {
        req.resume();
        return fail(res, 413, 'The workspace has reached its storage limit.');
      }
      const chunks = [];
      let size = 0;
      for await (const chunk of req.iterator({ destroyOnReturn: false })) {
        size += chunk.length;
        if (size > bodyLimit) {
          req.resume();
          return fail(res, 413, 'The workspace has reached its storage limit.');
        }
        chunks.push(chunk);
      }
      body = Buffer.concat(chunks);
    }
    if (isSchedule || isReport) {
      let payload = {};
      if (body) {
        try { payload = JSON.parse(body); } catch { return fail(res, 400, 'Invalid JSON.'); }
        if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return fail(res, 400, 'Invalid JSON.');
      }
      if (isDownload) {
        const credentials = req.headers.authorization;
        const host = schedule.downloadHost(credentials,fingerprint,payload.channel);
        if (!access.enterprise) {
          const {peer,source,error} = downloadProxy(req.socket.remoteAddress,req.headers['x-forwarded-for'],req.headers['x-forwarded-proto']);
          if (error) return denyHomeDownload(res,error,peer);
          if (!await matchesHostAddress(host.name,source)) return denyHomeDownload(res,'host_source_mismatch',peer,source);
          if (schedule.downloadHost(credentials,fingerprint,payload.channel).name!==host.name) {
            return denyHomeDownload(res,'host_address_changed',peer,source);
          }
        }
        const bundle = agentBundle(payload.channel,version);
        access.record({id:'agent:'+host.id,role:'agent'},req.method,url.pathname,200,payload.channel);
        return respond(res,bundle);
      }
      if (isGoBinaryDownload) {
        const credentials=req.headers.authorization;
        const host=schedule.runtimeHost(credentials,fingerprint,'linux');
        if (!access.enterprise) {
          const {peer,source,error}=downloadProxy(req.socket.remoteAddress,req.headers['x-forwarded-for'],req.headers['x-forwarded-proto']);
          if (error) return denyHomeDownload(res,error,peer);
          if (!await matchesHostAddress(host.name,source)) return denyHomeDownload(res,'host_source_mismatch',peer,source);
          if (schedule.runtimeHost(credentials,fingerprint,'linux').name!==host.name) return denyHomeDownload(res,'host_address_changed',peer,source);
        }
        const {body:binary,sha256}=goAgentBinary(payload.architecture);
        access.record({id:'agent:'+host.id,role:'agent'},req.method,url.pathname,200,payload.architecture);
        return res.writeHead(200,{'Cache-Control':'no-store','Content-Type':'application/octet-stream',
          'Content-Disposition':'attachment; filename="patchplan-agent-linux-'+payload.architecture+'"',
          'Content-Length':binary.length,'X-Content-Type-Options':'nosniff','X-Patchplan-SHA256':sha256,
          'X-Patchplan-Version':version}).end(binary);
      }
      if (isGoStage) {
        const result=schedule.api(url.pathname,req.method,payload,req.headers.authorization,url.searchParams,fingerprint,origin.startsWith('https://'));
        access.record({id:'agent:go-stage',role:'agent'},req.method,url.pathname,200,payload.architecture);
        return respond(res,result);
      }
      auditSubject=[payload.host,payload.channel,payload.id ?? payload.name,
        url.pathname==='/api/schedule/host-removal' && ['confirm-local-removal','force-removal'].includes(payload.action)?payload.action:null].filter(value=>typeof value==='string')
        .map(value=>value.replace(/[\x00-\x1f\x7f]/g,'').slice(0,160)).join(' / ');
      const result = isReport ? await reporting.api(url.pathname,req.method,payload,url.searchParams) :
        schedule.api(url.pathname,req.method,payload,req.headers.authorization,url.searchParams,fingerprint,origin.startsWith('https://'));
      if (url.pathname==='/api/schedule/exceptions' && req.method==='GET') result.canManage=['operator','admin'].includes(principal?.role);
      if (url.pathname==='/api/schedule/vulnerabilities' && req.method==='GET') result.canScan = principal?.role==='operator' || principal?.role==='admin';
      if (url.pathname==='/api/schedule' && req.method==='GET') result.canSchedule = principal?.role==='operator' || principal?.role==='admin';
      if (url.pathname==='/api/reports' && req.method==='GET') result.canManage = principal?.role==='admin';
      if (url.pathname==='/api/schedule/inventory' && req.method==='GET' && result.host) {
        result.canRequestScan = principal?.role==='operator' || principal?.role==='admin';
      }
      if (isRunner && url.pathname.endsWith('/enroll')) access.record({id:'device:'+fingerprint,role:'agent'},req.method,url.pathname,200,result.host+' / '+result.channel);
      if (principal && !auditSubject && typeof result?.id==='string') auditSubject=result.id;
      return respond(res,result);
    }
    const response = await worker.fetch(new Request(url, { method: req.method, headers: req.headers, body }), env);
    const headers = Object.fromEntries(response.headers);
    res.writeHead(response.status, headers).end(Buffer.from(await response.arrayBuffer()));
  } catch (error) {
    if (error instanceof InputError) return fail(res, error.status, error.message);
    console.error('HTTP request failed:', error.message);
    fail(res, 500, 'An internal error occurred.');
  }
});
server.listen(3000, '0.0.0.0', () => {
  console.log('Patchplan is listening on port 3000.');
  if (home?.configurationError) console.warn('Home sign-in unavailable. '+home.configurationError);
  sendDueReports();
});
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.once(signal, () => { clearInterval(clock); const pending=reporting.stop(); server.close(async () => { try { await pending; } finally { db.close(); } }); });
}
