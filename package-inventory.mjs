import {applicationKey} from './windows-central.mjs';
import {distributionReport} from './inventory.mjs';

export function packageInventory(db) {
  db.function('application_identity',{deterministic:true},(publisher,name,installed)=>
    applicationKey({publisher,name,installed}));
  const hosts=db.prepare(`WITH h AS (
    SELECT value->>'id' host,value->>'name' name,value->>'os' os,value->>'site' site,
      value->>'env' env,value->>'group' AS "group" FROM rollout_workspace,json_each(payload,'$.hosts')
    WHERE rollout_workspace.id=1 AND value->>'os' IN ('Windows','Linux')
      AND NOT EXISTS (SELECT 1 FROM host_removal WHERE host=value->>'id'))
    SELECT h.*,host_distribution(os,(${distributionReport})) distribution FROM h ORDER BY name,host`);
  const page=db.prepare(`WITH selected AS (
      SELECT value->>'host' host,value->>'os' os,value->>'name' hostname FROM json_each(:hosts)
    ), linux AS (
      SELECT s.*,i.payload,i.received FROM selected s JOIN runner_inventory i ON i.host=s.host
      WHERE s.os='Linux' AND i.channel='linux'
    ), installed_rows AS MATERIALIZED (
      SELECT l.host,l.hostname,l.os,l.received,j.value->>'name' name,j.value->>'installed' installed,
        j.value->>'latest' latest,coalesce(j.value->>'comparison','unknown') state,0 security,1 priority
      FROM linux l,json_each(coalesce(l.payload->'$.installedPackages.rows',l.payload->'$.repoPackages.rows','[]')) j
      WHERE coalesce(j.value->>'installed','')<>''
    ), offers AS (
      SELECT l.host,l.hostname,l.os,l.received,u.value->>'name' label,u.value->>'id' id,
        u.value->>'current' installed,u.value->>'candidate' latest,coalesce(u.value->>'security',0) security
      FROM linux l,json_each(l.payload,'$.updates') u
    ), linux_rows AS (
      SELECT * FROM installed_rows
      UNION ALL
      SELECT host,hostname,os,received,CASE WHEN substr(label,1,length(id)+2)=id||' (' AND substr(label,-1)=')'
        THEN coalesce((SELECT i.name FROM installed_rows i WHERE i.host=o.host AND i.installed=o.installed
          AND i.name=o.id||':'||substr(o.label,length(o.id)+3,length(o.label)-length(o.id)-3)),id)
        ELSE coalesce(nullif(label,''),id) END,installed,latest,'offered',security,0 FROM offers o
    ), ranked AS (
      SELECT *,row_number() OVER(PARTITION BY host,name,installed ORDER BY priority,security DESC,latest) rank
      FROM linux_rows WHERE name<>''
    ), win AS (
      SELECT s.*,r.result,coalesce(r.result->>'inventoryReceived',r.received) received
      FROM selected s JOIN trivy_scan r ON s.host=r.host WHERE s.os='Windows' AND r.result->>'platform'='windows'
    ), windows_updates AS (
      SELECT s.host,s.hostname,s.os,i.received,j.value->>'name' name,
        upper(trim(k.value)) installed,j.value->>'latest' latest,j.value->>'comparison' state
      FROM selected s JOIN runner_inventory i ON i.host=s.host AND i.channel='windows-update',
        json_each(i.payload,'$.installedPackages.rows') j,
        json_each('[' || replace(json_quote(j.value->>'installed'), ',', '","') || ']') k
      WHERE s.os='Windows' AND trim(coalesce(k.value,''))<>''
    ), packages AS (
      SELECT host,hostname,os,received,name,installed,latest,state,security,'linux' scope,'' publisher,name identity FROM ranked WHERE rank=1
      UNION ALL
      SELECT w.host,w.hostname,w.os,w.received,j.value->>'name',j.value->>'installed','','unknown',0,'machine',
        j.value->>'publisher',application_identity(j.value->>'publisher',j.value->>'name',j.value->>'installed')
      FROM win w,json_each(w.result,'$.applications') j
      UNION ALL
      SELECT host,hostname,os,received,min(name),installed,CASE WHEN count(DISTINCT nullif(latest,''))=1 THEN max(latest) ELSE '' END,
        CASE WHEN count(DISTINCT nullif(latest,''))=1 THEN 'different' ELSE 'unknown' END,0,'windows-update','',installed
      FROM windows_updates GROUP BY host,hostname,os,received,installed
    )
    SELECT *,count(*) OVER () AS match_count FROM packages WHERE (:scope='' OR scope=:scope) AND (:state='' OR state=:state)
      AND (:security=0 OR security=1) AND (:identity='' OR identity=:identity)
      AND (:q='' OR instr(lower(name),:q) OR instr(lower(publisher),:q) OR instr(lower(installed),:q) OR instr(lower(latest),:q)
        OR instr(lower(hostname),:q))
    ORDER BY name COLLATE NOCASE,hostname COLLATE NOCASE,host,scope,publisher,installed,latest LIMIT :limit OFFSET :offset`);
  return (params,limit=50,hostIds=null)=>{
    const all=hosts.all();
    const allowed=hostIds && new Set(hostIds);
    const selected=all.filter(h=>(!allowed || allowed.has(h.host)) && ['os','distribution','host','site','env','group'].every(k=>!params.get(k)||params.get(k)===h[k]));
    const number=Math.min(100000,Math.max(0,parseInt(params.get('page'),10)||0));
    const rows=page.all({hosts:JSON.stringify(selected),scope:params.get('scope')||'',
      state:params.get('state')||'',security:Number(params.get('security')==='1'),identity:params.get('identity')||'',
      q:(params.get('q')||'').trim().toLowerCase().slice(0,160),limit:limit+1,offset:number*limit});
    return {hosts:all,rows:rows.slice(0,limit),total:rows[0]?.match_count??0,more:rows.length>limit,page:number};
  };
}
