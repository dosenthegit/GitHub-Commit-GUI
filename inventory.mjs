const maxUpdates = 500;
const maxRepos = 100;
const fields = (item, allowed) => Object.fromEntries(allowed.map(name => [
  name, typeof item?.[name] === 'string' ? item[name].trim().slice(0, 360) : ''
]));
const maximum = (value, limit) => Number.isSafeInteger(value) && value >= 0 ? Math.min(value, limit) : 0;
const uniqueText = (values, max) => Array.isArray(values)
  ? [...new Set(values.filter(s => typeof s === 'string').map(s => s.trim().slice(0, 100)).filter(Boolean))].slice(0, max)
  : [];
const states = new Set(['ok','partial','error','unsupported']);
const record = value => Boolean(value && typeof value === 'object' && !Array.isArray(value));

function originOnly(value) {
  try {
    const url = new URL(value);
    return ['http:', 'https:','ftp:'].includes(url.protocol) && url.host
      ? url.protocol + '//' + url.host : '';
  } catch { return ''; }
}

const comparison = item => ['current','different'].includes(item.comparison) &&
  typeof item.latest === 'string' && item.latest.trim() && typeof item.installed === 'string' && item.installed.trim()
  ? item.comparison : 'unknown';

function normalizeInstalledPackages(raw) {
  if (!record(raw) || !states.has(raw.state) || !Array.isArray(raw.rows)) return undefined;
  const rows = raw.rows.slice(0,2500).filter(record).map(item=>({
    ...fields(item,['id','name','installed','latest','latestSource']), comparison:comparison(item),
  })).filter(item=>item.name && item.installed);
  const total = Math.max(rows.length,maximum(raw.total,100000));
  return {state:raw.state==='ok' && total>rows.length ? 'partial' : raw.state,total,rows};
}

function normalizeRepoPackages(raw, repoCount) {
  if (!record(raw) || !states.has(raw.state) || !Array.isArray(raw.rows)) return undefined;
  const references = values => Array.isArray(values) ? [...new Set(values.filter(index =>
    Number.isInteger(index) && index >= 0 && index < repoCount))].slice(0,100) : [];
  const rows = raw.rows.slice(0,2500).filter(record).map(item=>({
    ...fields(item,['name','installed','candidate','latest','latestSource']), comparison:comparison(item),
    installedRepos:references(item.installedRepos), updateRepos:references(item.updateRepos)
  })).filter(item=>item.name);
  const total = Math.max(rows.length, maximum(raw.total,100000));
  return {state:raw.state === 'ok' && total > rows.length ? 'partial' : raw.state, total, rows};
}

export function normalizeInventory(raw) {
  if (!record(raw) || !record(raw.system) || !Array.isArray(raw.updates) || !Array.isArray(raw.repos) ||
      !states.has(raw.updateState) || !states.has(raw.repoState)) return null;
  const system = {
    ...fields(raw.system, ['hostname','os','version','kernel','arch','cpu','diskName']),
    cores: maximum(raw.system.cores, 65536), ram: maximum(raw.system.ram, Number.MAX_SAFE_INTEGER),
    diskTotal: maximum(raw.system.diskTotal, Number.MAX_SAFE_INTEGER), diskFree: maximum(raw.system.diskFree, Number.MAX_SAFE_INTEGER),
    boot: maximum(raw.system.boot, Date.now()+60_000),
    ips: uniqueText(raw.system.ips, 30)
  };
  const updates = raw.updates.slice(0,maxUpdates).filter(record).map(item=>({
    ...fields(item,['id','name','current','candidate','source','category']),
    security:item.security === true, reboot:item.reboot === true
  })).filter(item=>item.id || item.name);
  const repos = raw.repos.slice(0,maxRepos).filter(record).map(item=>({
    ...fields(item,['name','kind','suite','status']), address:originOnly(item.address)
  })).filter(item=>item.name || item.address);
  const total = Math.max(updates.length, maximum(raw.total, 100000));
  return {
    system, updates, repos, total, repoPackages:normalizeRepoPackages(raw.repoPackages,repos.length),
    installedPackages:normalizeInstalledPackages(raw.installedPackages), packageComparison:raw.packageComparison===true, updateState:raw.updateState, repoState:raw.repoState,
    notes:uniqueText(raw.notes, 12),
    truncated:raw.truncated === true || total > updates.length || raw.repos.length > maxRepos
  };
}

export const inventoryMaxAge = 12 * 3600000;
export const completeInventory = (row, now) => Boolean(row?.active && row.after_patch &&
  row.received > 0 && now - row.received <= inventoryMaxAge && row.update_state === 'ok' &&
  !row.truncated && row.scan_error_at == null);

export const inventoryChangingStates = "'installed','verified','action','failed','noop'";

const distributions = [
  [/^ubuntu\b/i,'Ubuntu'], [/^alpine\b/i,'Alpine Linux'], [/^debian\b/i,'Debian'],
  [/^rocky\b/i,'Rocky Linux'], [/^almalinux\b/i,'AlmaLinux'], [/^red hat\b/i,'Red Hat Enterprise Linux'],
  [/^opensuse\b/i,'openSUSE'], [/^fedora\b/i,'Fedora'], [/^centos\b/i,'CentOS'],
  [/^oracle linux\b/i,'Oracle Linux'], [/^amazon linux\b/i,'Amazon Linux'],
  [/^linux mint\b/i,'Linux Mint'], [/^arch linux\b/i,'Arch Linux'], [/^suse\b/i,'SUSE Linux']
];
export function linuxDistribution(osName) {
  return distributions.find(([pattern])=>pattern.test(osName ?? ''))?.[1] ?? 'Unknown';
}

export function hostDistribution(family, osName) {
  if (family==='Linux') return linuxDistribution(osName);
  return family==='Windows' && /^Microsoft Windows\b|^Windows\b/i.test(osName ?? '')
    ? osName.replace(/^Microsoft\s+/i,'').trim() : 'Unknown';
}

// Use the newest named report from the host's OS family, independent of the selected patch channel.
export const distributionReport = `SELECT json_extract(d.payload,'$.system.os') FROM runner_inventory d
  WHERE d.host=h.host AND ((h.os='Linux' AND d.channel='linux') OR
    (h.os='Windows' AND d.channel IN ('windows-update','winget')))
    AND length(trim(json_extract(d.payload,'$.system.os')))>0
  ORDER BY d.received DESC, d.channel LIMIT 1`;

export function inventories(db, listHosts, now, registeredRunners) {
  const summarySql = `SELECT i.host,i.channel,i.received,i.update_state,i.total,i.scan_error,i.scan_error_at,i.scan_started_at,i.scan_requested,
    json_extract(i.payload,'$.truncated') AS truncated,
    json_extract(i.payload,'$.system.os') AS os, json_extract(i.payload,'$.system.version') AS version,
    r.host IS NOT NULL AND r.last_seen IS NOT NULL AND r.last_seen >= i.received AS active,
    NOT EXISTS (SELECT 1 FROM schedule_result q WHERE q.host=i.host AND q.channel=i.channel
      AND q.state IN (${inventoryChangingStates}) AND q.finished > i.received) AS after_patch
    FROM runner_inventory i LEFT JOIN (${registeredRunners}) r ON r.host=i.host AND r.channel=i.channel
    `;
  const summary=db.prepare(summarySql+' ORDER BY i.received DESC');
  const hostSummary=db.prepare(summarySql+' WHERE i.host=? ORDER BY i.received DESC');
  const distributionName = db.prepare(`SELECT (${distributionReport}) AS name
    FROM (SELECT ? AS host, ? AS os) h`);
  const distributionByHost = () => new Map(listHosts().map(host=>[
    host.id,hostDistribution(host.os,distributionName.get(host.id,host.os).name)
  ]));
  const registrations = db.prepare(registeredRunners);
  const get = db.prepare('SELECT host,channel,received,update_state,payload,scan_requested,scan_error,scan_error_at,scan_started_at,scan_offered_at FROM runner_inventory WHERE host=? ORDER BY received DESC,channel');
  const last = db.prepare('SELECT received,update_state,scan_requested,scan_error,scan_error_at,scan_attempt FROM runner_inventory WHERE host=? AND channel=?');
  const packageSnapshot = db.prepare("SELECT json_type(payload,'$.repoPackages') AS type, json_extract(payload,'$.packageComparison') AS comparison FROM runner_inventory WHERE host=? AND channel=?");
  const save = db.prepare(`INSERT INTO runner_inventory (host,channel,received,update_state,total,payload,scan_requested,scan_error,scan_error_at,scan_started_at) VALUES(?,?,?,?,?, ?,NULL,NULL,NULL,NULL)
    ON CONFLICT(host,channel) DO UPDATE SET received=excluded.received,update_state=excluded.update_state,total=excluded.total,payload=excluded.payload,scan_requested=NULL,scan_error=NULL,scan_error_at=NULL,scan_started_at=NULL,scan_attempt=NULL,scan_offered_at=NULL`);
  const saveScanFailure = db.prepare(`INSERT INTO runner_inventory (host,channel,received,update_state,total,payload,scan_requested,scan_error,scan_error_at,scan_started_at)
    VALUES(?,? ,?,'error',0,?,NULL,?,?,NULL) ON CONFLICT(host,channel) DO UPDATE SET
      update_state=CASE WHEN runner_inventory.received=0 AND runner_inventory.update_state='unknown' THEN 'error' ELSE runner_inventory.update_state END,
      payload=CASE WHEN runner_inventory.received=0 AND runner_inventory.update_state='unknown' THEN excluded.payload ELSE runner_inventory.payload END,
      scan_requested=NULL,scan_error=excluded.scan_error,scan_error_at=excluded.scan_error_at,scan_started_at=NULL,scan_attempt=NULL,scan_offered_at=NULL`);
  const saveBoot = db.prepare(`INSERT INTO host_boot (host,boot) VALUES (?,?)
    ON CONFLICT(host) DO UPDATE SET boot=MAX(host_boot.boot,excluded.boot)`);
  const completed = db.prepare(`SELECT MAX(finished) AS finished FROM schedule_result
    WHERE host=? AND channel=? AND state IN (${inventoryChangingStates})`);
  return {
    due(runner, time, request) {
      const row = last.get(runner.host,runner.channel);
      if (!row || row.scan_requested != null || row.scan_attempt != null) return true;
      if (row.scan_error_at != null) return time-row.scan_error_at >= 3600000;
      if (row.update_state==='ok' && (request.wantRepoPackages === true || request.wantInstalledPackages === true)) {
        const packageData = packageSnapshot.get(runner.host,runner.channel);
        if (request.wantRepoPackages === true && !packageData.type ||
            request.wantInstalledPackages === true && packageData.comparison !== 1) return true;
      }
      const interval = ['error','partial'].includes(row.update_state) ? 3600000 : 6*3600000;
      return time-row.received >= interval || completed.get(runner.host,runner.channel).finished > row.received;
    },
    save(runner, snapshot, time) {
      save.run(runner.host,runner.channel,time,snapshot.updateState,snapshot.total,JSON.stringify(snapshot));
      if (['ok','partial'].includes(snapshot.updateState)) {
        const offers=JSON.stringify(snapshot.updates.map(u=>({pkg:u.id || u.name,version:u.candidate || '',installed:u.current || '',security:Number(u.security)})));
        if (snapshot.updateState==='ok' && !snapshot.truncated) {
          db.prepare(`UPDATE offer_history SET resolved=? WHERE host=? AND channel=? AND resolved IS NULL AND (package,version) NOT IN
            (SELECT j.value->>'pkg',j.value->>'version' FROM json_each(?) j)`).run(time,runner.host,runner.channel,offers);
        }
        db.prepare(`INSERT INTO offer_history(host,channel,package,version,installed,first_seen,last_seen,security)
          SELECT ?,?,j.value->>'pkg',j.value->>'version',j.value->>'installed',?,?,j.value->>'security' FROM json_each(?) j WHERE true
          ON CONFLICT(host,channel,package,version) WHERE resolved IS NULL DO UPDATE SET last_seen=excluded.last_seen,installed=excluded.installed,security=max(offer_history.security,excluded.security)`)
          .run(runner.host,runner.channel,time,time,offers);
      }
      const boot = snapshot.system.boot;
      if (boot > 0 && boot <= time) saveBoot.run(runner.host,boot);
    },
    fail(runner, message, time) {
      const previous=get.all(runner.host).find(row=>row.channel===runner.channel);
      const failure=message.trim().slice(0, 1000) || 'The agent could not complete the package inventory scan.';
      const payload=previous && !(previous.received===0 && previous.update_state==='unknown') ? previous.payload :
        JSON.stringify({system:{},updates:[],repos:[],notes:[],updateState:'error',repoState:'error'});
      saveScanFailure.run(runner.host,runner.channel,previous?.received ?? time,payload,failure,time);
    },
    patchReady(runner, time) {
      const row=hostSummary.all(runner.host).find(item=>item.channel===runner.channel);
      return completeInventory(row,time);
    },
    distributionByHost,
    hostSummary(id) { return hostSummary.all(id); },
    list() {
      const distros = distributionByHost();
      const hosts = listHosts().map(({id,name,os,site,env,group})=>({id,name,os,site,env,group,distribution:distros.get(id) ?? 'Unknown'}));
      const {details,serverTime} = this.dashboard({rollout:true});
      const coverage = Object.fromEntries(details.map(row=>[row.id,{status:row.status,complete:row.complete,issues:row.inventoryIssues}]));
      return { hosts, coverage, snapshots:summary.all().map(({host,channel,received,update_state,total,active,after_patch,scan_error,scan_error_at,scan_started_at})=>
        ({host,channel,received,update_state,total,active,after_patch,scanError:scan_error,scanErrorAt:scan_error_at,scanStartedAt:scan_started_at})), serverTime };
    },
    dashboard({ report = false, rollout = false, channel } = {}) {
      const serverTime = now();
      const byHost = Map.groupBy(summary.all(), row => row.host);
      const registered = Map.groupBy(registrations.all(), row => row.host);
      const distros = report ? distributionByHost() : null;
      const systems = new Map();
      const details = [];
      const stats = { total:0, pending:0, clear:0, unknown:0, offers:0, incomplete:0, awaitingScan:0 };
      for (const host of listHosts()) {
        if (channel === 'winget' && host.os !== 'Windows') continue;
        const required = host.os === 'Linux' ? 'linux' : 'windows-update';
        const validChannel = row => channel ? row.channel === channel :
          row.channel === required || (required === 'windows-update' && row.channel === 'winget');
        const rows = (byHost.get(host.id) ?? []).filter(validChannel);
        const active = rows.filter(row => row.active);
        const info = active.find(row => row.os || row.version);
        const name = info?.os || host.os;
        const version = info?.version || (!info ? host.osVersion : '') || 'Unknown version';
        if (!systems.has(host.os)) systems.set(host.os,new Map());
        const versions = systems.get(host.os);
        const key = JSON.stringify([name,version]);
        if (!versions.has(key)) versions.set(key,{ name, version, count:0 });
        versions.get(key).count++;

        const expected = new Set([channel ?? required, ...(registered.get(host.id) ?? []).filter(validChannel).map(row => row.channel)]);
        const fresh = active.filter(row => completeInventory(row,serverTime));
        const offerReports = active.filter(row => row.received > 0 && ['ok','partial'].includes(row.update_state) &&
          (!row.after_patch || serverTime-row.received <= inventoryMaxAge));
        const offers = offerReports.reduce((sum,row) => sum+row.total,0);
        const currentOffers = fresh.reduce((sum,row) => sum+row.total,0);
        const awaitingScan = offerReports.some(row => row.total > 0 && !completeInventory(row,serverTime));
        const current = [...expected].every(channel => fresh.some(row => row.channel===channel));
        const status = offers ? 'pending' : current ? 'clear' : 'unknown';
        stats.total++;
        if (!current) stats.incomplete++;
        stats.offers += offers;
        if (awaitingScan) stats.awaitingScan++;
        stats[status]++;
        if (report || rollout) details.push({ id:host.id, name:host.name, os:host.os, osName:name, version,
          site:host.site, env:host.env, group:host.group, ...(distros ? {distribution:distros.get(host.id)} : {}), status, offers, currentOffers, awaitingScan, received:active[0]?.received,
          complete:current, channels:fresh.map(row=>row.channel),
          ...(rollout ? {
            inventoryEvidence:[...expected].map(channel=>{
              const row=active.find(scan=>scan.channel===channel);
              return {channel,received:row?.received || null,current:completeInventory(row,serverTime)};
            }),
            inventoryIssues:[...expected].flatMap(channel=>{
              const row = active.find(scan=>scan.channel===channel);
              if (!row) return [{channel,reason:'No report'}];
              if (row.scan_error_at!=null) return [{channel,reason:'Scan failed · '+row.scan_error}];
              if (!row.received) return [{channel,reason:row.scan_requested!=null?'Inventory scan queued':'No report'}];
              if (serverTime-row.received>inventoryMaxAge) return [{channel,reason:'Stale report'}];
              if (!row.after_patch) return [{channel,reason:'New scan required after maintenance'}];
              if (row.truncated) return [{channel,reason:'Limited inventory report'}];
              return row.update_state==='ok' ? [] : [{channel,reason:({
                partial:'Partial results', error:'Scan failed', unsupported:'Unsupported'
              })[row.update_state] ?? 'Incomplete scan'}];
            }),
            reportedOsVersion:active.find(row=>row.version)?.version ?? '',
            reportedOsName:active.find(row=>row.version)?.os ?? info?.os ?? '',
            cleanScans:Object.fromEntries(fresh.filter(row=>row.update_state==='ok' && row.total===0).map(row=>[row.channel,row.received])),
            scanFailed:active.some(row=>row.scan_error_at!=null || serverTime-row.received <= 12*3600000 && ['error','unsupported'].includes(row.update_state)),
          } : {}) });

      }
      return { serverTime, stats, details:report||rollout?details:undefined, systems:[...systems].map(([os,versions]) => {
        const rows = [...versions.values()].sort((a,b) => a.name.localeCompare(b.name,'en',{numeric:true}) ||
          a.version.localeCompare(b.version,'en',{numeric:true}));
        return { os, versions:rows, total:rows.reduce((sum,row) => sum+row.count,0) };
      }).sort((a,b) => a.os.localeCompare(b.os,'en')) };
    },
    detail(id) {
      const host = listHosts().find(h=>h.id===id);
      if (!host) return null;
      return {
        host:{id:host.id,name:host.name,os:host.os,site:host.site,env:host.env,group:host.group},
        snapshots:get.all(id).map(row=>({channel:row.channel, received:row.received, scanRequested:row.scan_requested,scanStartedAt:row.scan_started_at,scanOfferedAt:row.scan_offered_at,
          scanError:row.scan_error,scanErrorAt:row.scan_error_at,...JSON.parse(row.payload)})), serverTime:now()
      };
    }
  };
}
