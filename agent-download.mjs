import { lookup } from 'node:dns/promises';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { gzipSync } from 'node:zlib';
import { isIP } from 'node:net';
import { InputError } from './schedule.mjs';

const linux = {directory:'linux',bootstrap:'Get-PatchplanAgent.sh',
  files:['install.sh','patchplan-runner.py','patchplan_inventory.py','patchplan-agent.service','patchplan-agent.timer']};
const windows = {directory:'windows',bootstrap:'Get-PatchplanAgent.ps1',
  files:['Install-Runner.ps1','Inventory.ps1','Runner.ps1','Transport.ps1']};
const channels = new Map([['linux',linux],['windows-update',windows],['winget',windows]]);
const read = (platform,file) => readFileSync(new URL('./agents/'+platform.directory+'/'+file,import.meta.url));
const goArtifactCache = new Map();

export function goAgentBinary(architecture) {
  if (!['amd64','arm64'].includes(architecture)) throw new InputError('Unsupported Go agent architecture.');
  let body=goArtifactCache.get(architecture);
  if (!body) {
    body=readFileSync(new URL('./agents/go/build/patchplan-agent-linux-'+architecture,import.meta.url));
    goArtifactCache.set(architecture,body);
  }
  return {body,sha256:createHash('sha256').update(body).digest('hex')};
}

export function goAgentManifest(architecture,version) {
  const {sha256}=goAgentBinary(architecture);
  const serviceFiles=['patchplan-agent-go.service','patchplan-agent-go.timer','patchplan-agent-go.openrc',
    'patchplan-agent-go-rollback.service','patchplan-agent-go-rollback.timer','patchplan-agent-go-rollback.openrc',
    'patchplan-agent-go-rollback.sh','patchplan-agent-go-rollback-openrc.sh'];
  return {version,channel:'linux',runtime:'go',architecture,sha256,
    serviceFiles:Object.fromEntries(serviceFiles.map(file=>[file,read({directory:'go'},file).toString('base64')]))};
}

export function agentBootstrap(channel, origin) {
  const platform = channels.get(channel);
  if (!platform) throw new InputError('Unknown agent channel.');
  const httpsOrigin = origin?.startsWith('https://') ? origin : null;
  let body = read(platform,platform.bootstrap);
  if (platform===windows) {
    const defaults = ["if (-not $Channel) { $Channel = '"+channel+"' }"];
    if (httpsOrigin) {
      defaults.push("if (-not $Server) { $Server = [uri]'"+httpsOrigin.replaceAll("'","''")+"' }");
    }
    const transportLine = ". (Join-Path $PSScriptRoot 'Transport.ps1') # PATCHPLAN_TRANSPORT";
    body = body.toString('utf8').replace('# PATCHPLAN_DEFAULTS',()=>defaults.join('\n'))
      .replace(transportLine,()=>read(platform,'Transport.ps1').toString('utf8'));
  } else if (httpsOrigin) {
    body = body.toString('utf8').replace("default_server='' # PATCHPLAN_SERVER_DEFAULT",
      ()=>"default_server='"+httpsOrigin.replaceAll("'","'\"'\"'")+"'");
  }
  return {filename:platform.bootstrap,body};
}

let windowsArtifact;
export function windowsAgentArtifact(hash) {
  if (!windowsArtifact) {
    const binary=readFileSync(new URL('./agents/go/build/patchplan-windows-inventory.exe',import.meta.url));
    windowsArtifact={sha256:createHash('sha256').update(binary).digest('hex'),gzip:gzipSync(binary).toString('base64')};
  }
  if (hash!==undefined && hash!==windowsArtifact.sha256) throw new InputError('Windows agent artifact changed.',409);
  return windowsArtifact;
}

function windowsRunner() {
  const script=read(windows,'Runner.ps1').toString('utf8');
  try {
    return script.replace('# PATCHPLAN_WINDOWS_INVENTORY',()=>"$script:inventoryHash = '"+windowsAgentArtifact().sha256+"'");
  } catch (error) {
    if (error.code==='ENOENT') return script;
    throw error;
  }
}

export function agentBundle(channel,version) {
  const platform = channels.get(channel);
  if (!platform) throw new InputError('Unknown agent channel.');
  return {version,channel,files:Object.fromEntries(platform.files.map(file=>[file,(platform===windows && file==='Runner.ps1' ? Buffer.from(windowsRunner()) : read(platform,file)).toString('base64')]))};
}

function normalizeAddress(input) {
  if (typeof input!=='string' || input.includes('%')) return '';
  const family = isIP(input);
  if (family===4) return input;
  if (family!==6) return '';
  const canonical = new URL('http://['+input+']/').hostname.slice(1,-1);
  const mapped = /^::ffff:([a-f0-9]{1,4}):([a-f0-9]{1,4})$/.exec(canonical);
  if (!mapped) return canonical;
  const high = Number.parseInt(mapped[1],16), low = Number.parseInt(mapped[2],16);
  return [high>>8,high&255,low>>8,low&255].join('.');
}

export function downloadProxyContext(configuredProxies) {
  const proxies = (configuredProxies || '').split(',').map(value=>value.trim()).filter(Boolean).map(value=>{
    const address = normalizeAddress(value);
    if (!address) throw new Error('PATCHPLAN_AGENT_TRUSTED_PROXIES must contain only individual IP addresses.');
    return address;
  });
  return (immediatePeer,forwarded,protocol) => {
    const peer = normalizeAddress(immediatePeer);
    if (!proxies.includes(peer)) return {peer,error:'proxy_not_trusted'};
    if (protocol!=='https') return {peer,error:'proxy_https_header_invalid'};
    const source = normalizeAddress(typeof forwarded==='string' ? forwarded.split(',').at(-1).trim() : '');
    if (!source) return {peer,error:'proxy_client_ip_invalid'};
    return {peer,source};
  };
}

export async function matchesHostAddress(hostname,source) {
  const hostAddress = normalizeAddress(hostname);
  if (hostAddress) return hostAddress===source;
  const name = hostname.toLowerCase().replace(/\.$/,'');
  if (name.length>253 || !name.split('.').every(label=>/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))) return false;
  try {
    const resolved = await lookup(name,{all:true});
    return resolved.some(({address})=>normalizeAddress(address)===source);
  } catch { return false; }
}

export function agentRuntime(channel, version) {
  const platform = channels.get(channel);
  if (!platform) throw new InputError('Unknown agent channel.');
  if (platform===linux) {
    return {version,channel,files:Object.fromEntries(['patchplan-runner.py','patchplan_inventory.py']
      .map(file=>[file,read(platform,file).toString('base64')]))};
  }
  let runner = windowsRunner();
  for (const file of ['Transport.ps1','Inventory.ps1']) {
    runner = runner.replace(". (Join-Path $PSScriptRoot '"+file+"')",()=>read(platform,file).toString('utf8'));
  }
  return {version,channel,files:{'Runner.ps1':Buffer.from('﻿'+runner).toString('base64')}};
}
