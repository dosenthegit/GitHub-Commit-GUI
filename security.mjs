import { createHash, timingSafeEqual, X509Certificate } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { InputError } from './schedule.mjs';

const roles = {viewer:1,operator:2,admin:3};
const digest = value => createHash('sha256').update(value).digest();

export function securityMode(configuredMode = 'enterprise') {
  const mode = configuredMode === 'lab' ? 'home' : configuredMode || 'enterprise';
  if (!['enterprise', 'home'].includes(mode)) {
    throw new Error('Invalid PATCHPLAN_SECURITY_MODE. Set it to enterprise or home.');
  }
  return mode;
}

export function security(db, config = process.env) {
  const mode = securityMode(config.PATCHPLAN_SECURITY_MODE);
  const enterprise = mode === 'enterprise';
  let proof;
  if (enterprise) {
    const secret = (config.PATCHPLAN_GATEWAY_SECRET_FILE
      ? readFileSync(config.PATCHPLAN_GATEWAY_SECRET_FILE, 'utf8')
      : config.PATCHPLAN_GATEWAY_SECRET || '').trim();
    if (!/^[a-f0-9]{64}$/.test(secret)) {
      throw new Error('Enterprise mode requires a 64-character hexadecimal gateway secret. Set PATCHPLAN_GATEWAY_SECRET or PATCHPLAN_GATEWAY_SECRET_FILE. For an isolated home lab, explicitly set PATCHPLAN_SECURITY_MODE=home.');
    }
    proof = digest(secret);
  }
  db.exec(`CREATE TABLE IF NOT EXISTS security_audit (
    id INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor TEXT NOT NULL, role TEXT NOT NULL,
    method TEXT NOT NULL, path TEXT NOT NULL, status INTEGER NOT NULL, subject TEXT NOT NULL DEFAULT ''
  )`);
  const append=db.prepare('INSERT INTO security_audit(at,actor,role,method,path,status,subject) VALUES (?,?,?,?,?,?,?)');
  function gateway(headers,origin) {
    const presented=headers['x-patchplan-gateway'];
    if (!origin.startsWith('https://') || typeof presented!=='string' || !timingSafeEqual(digest(presented),proof))
      throw new InputError('A trusted HTTPS gateway is required.',403);
  }
  function user(headers,origin) {
    if (!enterprise) throw new InputError('Sign in to Patchplan.',401);
    gateway(headers,origin);
    const id=headers['x-patchplan-user'];
    const role=headers['x-patchplan-role'];
    if (typeof id!=='string' || !id.trim() || id.length>256 || /[\x00-\x1f\x7f]/.test(id) || !Object.hasOwn(roles,role))
      throw new InputError('Sign in with an authorized Patchplan account.',401);
    return {id,role};
  }
  function agent(headers,origin) {
    if (!enterprise) return '';
    gateway(headers,origin);
    const cert=headers['x-patchplan-client-cert'];
    if (typeof cert!=='string' || !cert || cert.length>8192) throw new InputError('A verified client certificate is required.',401);
    try { return new X509Certificate(decodeURIComponent(cert)).fingerprint256.replaceAll(':','').toLowerCase(); }
    catch { throw new InputError('Invalid client certificate.',401); }
  }
  function authorize(principal,method,path) {
    const read=['GET','HEAD'].includes(method);
    const needed=path==='/api/security/audit'||(!read&&(path==='/api/workspace'||path==='/api/schedule/runner'||path==='/api/schedule/agent-update'||path==='/api/schedule/host-removal'||path.startsWith('/api/reports')))
      ? 'admin' : !read?'operator':'viewer';
    if (roles[principal.role] < roles[needed]) throw new InputError('Your Patchplan role does not allow this action.',403);
  }
  return {mode,enterprise,user,agent,authorize,record(principal,method,path,status,subject=''){
    append.run(Date.now(),principal.id,principal.role,method,path,status,subject);
  },history(){return db.prepare('SELECT * FROM security_audit ORDER BY id DESC LIMIT 200').all();}};
}
