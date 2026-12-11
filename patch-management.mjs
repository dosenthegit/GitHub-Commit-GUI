import { inventoryChangingStates, distributionReport, hostDistribution } from './inventory.mjs';

const text = (value, limit = 360) => typeof value === 'string' ? value.trim().slice(0,limit) : '';
export const patchChannels = ['linux','windows-update','winget'];
export function isPatchPackage(channel, value) {
  const pattern = {
    linux:/^[a-zA-Z0-9][a-zA-Z0-9.+_:-]{0,119}$/,
    'windows-update':/^KB\d{4,10}$/i,
    winget:/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,149}$/
  }[channel];
  return typeof value === 'string' && pattern?.test(value) === true;
}

const filters = ['os','site','env','host','group','channel','distribution'];
const orders = {
  package:'display_name COLLATE NOCASE ASC, channel ASC, package ASC',
  hosts:'host_count DESC, display_name COLLATE NOCASE ASC, channel ASC, package ASC',
  security:'security DESC, display_name COLLATE NOCASE ASC, channel ASC, package ASC',
  recent:'last_report DESC, display_name COLLATE NOCASE ASC, channel ASC, package ASC',
  os:'os COLLATE NOCASE ASC, display_name COLLATE NOCASE ASC, channel ASC, package ASC',
  host:'first_host COLLATE NOCASE ASC, display_name COLLATE NOCASE ASC, channel ASC, package ASC',
  group:'first_group COLLATE NOCASE ASC, display_name COLLATE NOCASE ASC, channel ASC, package ASC'
};
const base = registeredRunners => `
  WITH host_inventory AS (
    SELECT json_extract(h.value,'$.id') AS host, json_extract(h.value,'$.name') AS host_name,
      json_extract(h.value,'$.os') AS os, json_extract(h.value,'$.site') AS site,
      json_extract(h.value,'$.env') AS env, json_extract(h.value,'$.group') AS host_group
    FROM rollout_workspace w, json_each(w.payload,'$.hosts') h WHERE w.id=1
  ), snapshots AS (
    SELECT h.*,i.channel,i.received,i.update_state,i.payload,i.scan_error_at,
      json_extract(i.payload,'$.truncated') AS truncated,
      EXISTS(SELECT 1 FROM schedule_result q WHERE q.host=i.host AND q.channel=i.channel
        AND q.finished>i.received AND q.state IN (${inventoryChangingStates})) AS needs_scan,
      EXISTS(SELECT 1 FROM (${registeredRunners}) a WHERE a.host=i.host AND a.channel=i.channel) AS registered
    FROM host_inventory h JOIN runner_inventory i ON i.host=h.host
    WHERE (:os='' OR h.os=:os) AND (:site='' OR h.site=:site) AND (:env='' OR h.env=:env)
      AND (:distribution='' OR host_distribution(h.os,(${distributionReport}))=:distribution)
      AND (:host='' OR h.host=:host) AND (:group='' OR h.host_group=:group) AND (:channel='' OR i.channel=:channel)
  ), reported AS MATERIALIZED (
    SELECT s.host,s.host_name,s.os,s.site,s.env,s.host_group,s.channel,s.received,s.update_state,s.registered,s.needs_scan,s.scan_error_at,s.truncated,
      coalesce(json_extract(u.value,'$.id'),'') AS reported_id,
      coalesce(nullif(json_extract(u.value,'$.id'),''), json_extract(u.value,'$.name'),'') AS package,
      coalesce(nullif(json_extract(u.value,'$.name'),''), json_extract(u.value,'$.id'),'') AS display_name,
      coalesce(json_extract(u.value,'$.current'),'') AS installed,
      coalesce(json_extract(u.value,'$.candidate'),'') AS version,
      coalesce(json_extract(u.value,'$.security'),0) AS security,
      coalesce(json_extract(u.value,'$.reboot'),0) AS reboot,
      coalesce(json_extract(u.value,'$.source'),'') AS source,
      coalesce(json_extract(u.value,'$.category'),'') AS category,'' AS candidate,'offered' AS kind
    FROM snapshots s, json_each(s.payload,'$.updates') u
  ), repo_differences AS (
    SELECT s.host,s.host_name,s.os,s.site,s.env,s.host_group,s.channel,s.received,s.update_state,s.registered,s.needs_scan,s.scan_error_at,s.truncated,
      '' AS reported_id,
      json_extract(p.value,'$.name') AS package,json_extract(p.value,'$.name') AS display_name,
      json_extract(p.value,'$.installed') AS installed,json_extract(p.value,'$.latest') AS version,0 AS security,0 AS reboot,
      coalesce(json_extract(p.value,'$.latestSource'),'') AS source,
      '' AS category,coalesce(json_extract(p.value,'$.candidate'),'') AS candidate,'repository' AS kind
    FROM snapshots s, json_each(s.payload,'$.repoPackages.rows') p
    WHERE s.channel='linux' AND json_extract(p.value,'$.comparison')='different'
      AND coalesce(json_extract(p.value,'$.name'),'')<>''
      AND coalesce(json_extract(p.value,'$.installed'),'')<>''
      AND coalesce(json_extract(p.value,'$.latest'),'')<>''
      AND NOT EXISTS (
        SELECT 1 FROM reported r WHERE r.host=s.host AND r.channel=s.channel
          AND r.package=json_extract(p.value,'$.name')
      )
      AND (instr(json_extract(p.value,'$.name'),':')=0 OR NOT EXISTS (
        SELECT 1 FROM reported r WHERE r.host=s.host AND r.channel=s.channel
          AND r.package=substr(json_extract(p.value,'$.name'),1,instr(json_extract(p.value,'$.name'),':')-1)
          AND r.installed=json_extract(p.value,'$.installed')
      ))
  ), offers AS (
    SELECT * FROM reported
    UNION ALL SELECT * FROM repo_differences
  )
`;

const eligible = o => o.kind==='offered' && o.registered && o.update_state==='ok' && o.scan_error_at==null && !o.truncated
  && (o.channel==='linux'?o.os==='Linux':o.os==='Windows') && o.reported_id === o.package && isPatchPackage(o.channel,o.package);

const asTargets = (rows, now) => {
  const grouped = Map.groupBy(rows,row=>row.host);
  return [...grouped.values()].map(variants=>{
    const offered = variants.filter(v=>v.kind==='offered');
    const row = offered[0] ?? variants[0];
    const stale = now-row.received > 12*3600000;
    const duplicate = new Set(offered.map(v=>JSON.stringify([v.version,v.installed]))).size > 1;
    const repoNote = row.source.includes('-backports') ? 'Backports · unavailable as a standard update' :
      'Version difference · unavailable as a standard update';
    return {
      host:row.host, name:row.host_name, os:row.os, site:row.site, env:row.env, group:row.host_group,
      installed:row.installed, category:row.category, version:row.version, source:row.source, candidate:row.candidate, kind:row.kind, received:row.received, reboot:variants.some(v=>v.reboot),
      selectable:eligible(row) && !duplicate && !stale && !row.needs_scan,
      reason:row.kind==='repository'?repoNote:row.scan_error_at!=null?'Latest inventory scan failed':row.needs_scan?'Waiting for inventory after maintenance':stale?'Report older than 12 hours. Request a new scan.':duplicate?'Multiple package versions on the same host':!row.registered?'No registered agent':
        row.reported_id !== row.package || !isPatchPackage(row.channel,row.package)?'No unambiguous package ID':!eligible(row)?'Review the inventory scan':''
    };
  });
};

export function patchManagement(db, registeredRunners, clock) {
  db.function('host_distribution',{deterministic:true},hostDistribution);
  const cte = base(registeredRunners);
  const listBase = cte+`
    , grouped AS (
      SELECT channel,package,min(display_name) AS display_name,count(DISTINCT host) AS host_count,
        min(os) AS os,min(host_name) AS first_host,min(host_group) AS first_group,
        count(DISTINCT CASE WHEN kind='offered' THEN host END) AS offered_hosts,
        count(DISTINCT CASE WHEN kind='repository' THEN host END) AS repository_hosts,
        max(security) AS security,max(reboot) AS reboot,max(received) AS last_report
      FROM offers WHERE package<>'' AND (:security=0 OR security=1) AND (:state='' OR kind=:state)
        AND (:search='' OR instr(lower(package),:search)>0 OR instr(lower(display_name),:search)>0)
      GROUP BY channel,package
    )`;
  const count = db.prepare(listBase+' SELECT count(*) AS total FROM grouped');
  const pages = Object.fromEntries(Object.entries(orders).map(([field,sort])=>[field,
    db.prepare(listBase+' SELECT *,count(*) OVER () AS match_count FROM grouped ORDER BY '+sort+' LIMIT 40 OFFSET :offset')]));
  const details = db.prepare(cte+` SELECT * FROM offers WHERE package=:package AND channel=:channel AND (:security=0 OR security=1) AND (:state='' OR kind=:state)
    ORDER BY host_name COLLATE NOCASE,host,version`);
  const current = db.prepare(cte+` SELECT * FROM reported WHERE package=:package AND channel=:channel
    AND host IN (SELECT value FROM json_each(:selected)) ORDER BY host_name COLLATE NOCASE,host,version`);
  const blank = Object.fromEntries(filters.map(field=>[field,'']));
  const state = params => ['offered','repository'].includes(params.get('state')) ? params.get('state') : '';
  const args = params=>Object.fromEntries(filters.map(field=>[field,text(params.get(field))]));
  return {
    list(params) {
      const query = {...args(params),search:text(params.get('q'),100).toLowerCase(),security:params.get('security')==='1'?1:0,state:state(params)};
      const requested = Number.parseInt(params.get('page'),10);
      let page = Number.isSafeInteger(requested) ? Math.min(1_000_000,Math.max(0,requested)) : 0;
      const sort = params.get('sort');
      const statement = Object.hasOwn(pages,sort)?pages[sort]:pages.package;
      let rows = statement.all({...query,offset:page*40});
      let total = rows[0]?.match_count ?? 0;
      if (!rows.length && page>0) {
        total = count.get(query).total;
        page = Math.max(0,Math.ceil(total/40)-1);
        if (total) rows = statement.all({...query,offset:page*40});
      }
      return {total,page,rows:rows.map(({match_count,...row})=>row)};
    },
    targets(params) {
      return asTargets(details.all({...args(params),package:text(params.get('package')),
        security:params.get('security')==='1'?1:0,state:state(params)}),clock());
    },
    selected(channel, packageId, hostIds, distribution = '') {
      return asTargets(current.all({...blank,distribution,channel,package:packageId,selected:JSON.stringify(hostIds)}),clock());
    }
  };
}
