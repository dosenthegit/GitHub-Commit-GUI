import {packageInventory} from './package-inventory.mjs';
import { timeZone } from './timezone.mjs';
import { vulnerabilities } from './vulnerabilities.mjs';
import { patchManagement, patchChannels, isPatchPackage } from './patch-management.mjs';
import { inventories, normalizeInventory, completeInventory, inventoryMaxAge } from './inventory.mjs';
import { createHash, randomBytes, randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';

const minute = 60_000;
const civilTime = new Intl.DateTimeFormat('sv-SE', {
  timeZone, year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
});
const windows = ['windows-update', 'winget'];
const operations = ['linux', ...windows, 'reboot', 'trivy'];
const digest = value => createHash('sha256').update(value).digest();
export class InputError extends Error {
  constructor(message, status = 400) { super(message); this.status = status; }
}
const requireValue = (ok, message) => { if (!ok) throw new InputError(message); };
const text = (value, limit) => typeof value === 'string' ? value.trim().slice(0, limit) : '';
export const wallTime = t => civilTime.format(new Date(t)).replace(' ', 'T');

export function wallToInstant(wall) {
  const utc = Date.parse(wall + ':00Z');
  if (!Number.isFinite(utc)) return null;
  // Check offsets on both sides of possible transitions. On overlap use the first occurrence.
  const day = 86_400_000;
  const offsets = new Set([utc-day,utc,utc+day].map(t=>Date.parse(wallTime(t)+':00Z')-t));
  return [...offsets].map(offset=>utc-offset).sort((a,b)=>a-b).find(t=>wallTime(t)===wall) ?? null;
}

export function nextDue(wall, repeat, after) {
  const anchor = Date.parse(wall + ':00Z');
  const currentCivil = Date.parse(wallTime(after) + ':00Z');
  const step = (repeat === 'weekly' ? 7 : 1) * 1440 * minute;
  let index = Math.max(0, Math.floor((currentCivil - anchor) / step) - 1);
  while (true) {
    const candidate = new Date(anchor + index++ * step).toISOString().slice(0, 16);
    const instant = wallToInstant(candidate);
    if (instant !== null && instant > after) return instant;
  }
}

function packageSelection(action, input) {
  requireValue(input == null || typeof input==='string' && input.length<=4000,'Enter a package list of at most 4,000 characters.');
  const ids = (input ?? '').trim().split(/[\s,;]+/).filter(Boolean);
  const selected = [...new Set(action==='windows-update' ? ids.map(id=>id.toUpperCase()) : ids)];
  requireValue(selected.length <= 50 && selected.every(item => isPatchPackage(action,item)), 'Enter valid package IDs or KB numbers. A job can target up to 50 packages.');
  return selected;
}

export function scheduler(db, clock = Date.now, {enterprise = false, agentRelease, autoUpdate = false, runtimeBundle, goRuntimeBundle, windowsRuntimeArtifact, centralTrivy = false} = {}) {
  db.exec('PRAGMA foreign_keys=ON;');
  db.exec(readFileSync(new URL('./drizzle/0001_scheduler.sql', import.meta.url), 'utf8'));
  const query = sql => db.prepare(sql);
  function transaction(work) {
    db.exec('BEGIN IMMEDIATE');
    try {
      const result = work();
      db.exec('COMMIT');
      return result;
    } catch (error) {
      db.exec('ROLLBACK');
      throw error;
    }
  }
  transaction(() => {
    const version=query('PRAGMA user_version').get().user_version;
    if (version < 1) db.exec(readFileSync(new URL('./drizzle/0003_schedule_management.sql', import.meta.url), 'utf8'));
    if (version < 2) db.exec(readFileSync(new URL('./drizzle/0007_job_reservations.sql', import.meta.url), 'utf8'));
    const runColumns=new Set(query('PRAGMA table_info(schedule_run)').all().map(row=>row.name));
    if (!runColumns.has('host_delay_minutes')) db.exec('ALTER TABLE schedule_run ADD COLUMN host_delay_minutes INTEGER NOT NULL DEFAULT 0');
    const resultColumns=new Set(query('PRAGMA table_info(schedule_result)').all().map(row=>row.name));
    if (!resultColumns.has('target_order')) db.exec('ALTER TABLE schedule_result ADD COLUMN target_order INTEGER NOT NULL DEFAULT 0');
    const planColumns=new Set(query('PRAGMA table_info(schedule_plan)').all().map(row=>row.name));
    if (!planColumns.has('host_delay_minutes')) db.exec('ALTER TABLE schedule_plan ADD COLUMN host_delay_minutes INTEGER NOT NULL DEFAULT 0');
  });

  function existingPlan(value) {
    const plan = query('SELECT * FROM schedule_plan WHERE id=? AND deleted=0').get(text(value,80));
    if (!plan) throw new InputError('Schedule not found.',404);
    return plan;
  }

  function requireRevision(plan, revision) {
    if (!Number.isInteger(revision) || plan.revision !== revision) {
      throw new InputError('The schedule has changed. Refresh the list and reopen the schedule.',409);
    }
  }

  function workspace() {
    const row = query('SELECT payload FROM rollout_workspace WHERE id = 1').get();
    return row ? JSON.parse(row.payload) : {hosts:[]};
  }
  function contactThreshold(data) {
    const hours = Number(data.threshold);
    return Number.isInteger(hours) && hours>=1 && hours<=8760 ? hours : 48;
  }
  const hosts = () => workspace().hosts;
  db.exec(readFileSync(new URL('./drizzle/0002_inventory.sql', import.meta.url), 'utf8'));
  db.exec(readFileSync(new URL('./drizzle/0004_patch_management.sql', import.meta.url), 'utf8'));
  db.exec(readFileSync(new URL('./drizzle/0006_agent_enrollment.sql',import.meta.url),'utf8'));
  db.exec(readFileSync(new URL('./drizzle/0008_host_removal.sql',import.meta.url),'utf8'));
  if (!query('PRAGMA table_info(runner_inventory)').all().some(column=>column.name==='scan_requested')) {
    db.exec('ALTER TABLE runner_inventory ADD COLUMN scan_requested INTEGER');
  }
  const inventoryColumns=new Set(query('PRAGMA table_info(runner_inventory)').all().map(column=>column.name));
  if (!inventoryColumns.has('scan_error')) db.exec('ALTER TABLE runner_inventory ADD COLUMN scan_error TEXT');
  if (!inventoryColumns.has('scan_error_at')) db.exec('ALTER TABLE runner_inventory ADD COLUMN scan_error_at INTEGER');
  if (!inventoryColumns.has('scan_started_at')) db.exec('ALTER TABLE runner_inventory ADD COLUMN scan_started_at INTEGER');
  if (!inventoryColumns.has('scan_attempt')) db.exec('ALTER TABLE runner_inventory ADD COLUMN scan_attempt TEXT');
  if (!inventoryColumns.has('scan_offered_at')) db.exec('ALTER TABLE runner_inventory ADD COLUMN scan_offered_at INTEGER');
  function queueInventory(host, channel, now) {
    query(`INSERT INTO runner_inventory (host,channel,received,update_state,total,payload,scan_requested)
      VALUES(?,?,0,'unknown',0,'{"system":{},"updates":[],"repos":[],"notes":[]}',?)
      ON CONFLICT(host,channel) DO UPDATE SET scan_requested=excluded.scan_requested,
        scan_started_at=NULL,scan_attempt=NULL,scan_offered_at=NULL`).run(host,channel,now);
    query(`UPDATE schedule_result SET reservation=NULL,reservation_expires=NULL
      WHERE host=? AND channel=? AND state='waiting' AND reservation IS NOT NULL AND run_id IN
        (SELECT id FROM schedule_run WHERE action IN ('linux','windows-update','winget'))`).run(host,channel);
  }
  function inventoryAttempt(runner) {
    return query('SELECT scan_attempt,scan_offered_at,scan_started_at FROM runner_inventory WHERE host=? AND channel=?')
      .get(runner.host,runner.channel);
  }
  function offerInventory(runner, now) {
    const current=inventoryAttempt(runner);
    if (current?.scan_attempt) return current.scan_attempt;
    const id=randomUUID();
    query(`INSERT INTO runner_inventory (host,channel,received,update_state,total,payload,scan_attempt,scan_offered_at)
      VALUES(?,?,0,'unknown',0,'{"system":{},"updates":[],"repos":[],"notes":[]}',?,?)
      ON CONFLICT(host,channel) DO UPDATE SET scan_attempt=excluded.scan_attempt,
        scan_offered_at=excluded.scan_offered_at,scan_started_at=NULL`).run(runner.host,runner.channel,id,now);
    return id;
  }

  db.exec(`CREATE TABLE IF NOT EXISTS host_agent_event (
    id INTEGER PRIMARY KEY, host TEXT NOT NULL, channel TEXT NOT NULL,
    recorded INTEGER NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL
  );
  CREATE INDEX IF NOT EXISTS host_agent_event_recent ON host_agent_event(host,id DESC)`);
  function recordAgentEvent(runner, now, kind, message) {
    query('INSERT INTO host_agent_event(host,channel,recorded,kind,message) VALUES(?,?,?,?,?)')
      .run(runner.host,runner.channel,now,kind,text(message,1200));
    query(`DELETE FROM host_agent_event WHERE host=? AND id IN (
      SELECT id FROM host_agent_event WHERE host=? ORDER BY id DESC LIMIT -1 OFFSET 50
    )`).run(runner.host,runner.host);
  }
  transaction(()=>{
    const columns = new Set(query('PRAGMA table_info(schedule_runner)').all().map(row=>row.name));
    if (!columns.has('agent_version')) db.exec('ALTER TABLE schedule_runner ADD COLUMN agent_version TEXT');
    if (!columns.has('update_requested')) db.exec('ALTER TABLE schedule_runner ADD COLUMN update_requested INTEGER');
    if (!columns.has('agent_runtime')) db.exec("ALTER TABLE schedule_runner ADD COLUMN agent_runtime TEXT NOT NULL DEFAULT 'legacy'");
    query(`UPDATE schedule_runner SET agent_runtime=CASE WHEN channel='linux' THEN 'python' ELSE 'powershell' END
      WHERE agent_runtime='legacy'`).run();
  });
  const registeredRunners=`SELECT r.host,r.channel,r.last_seen,r.agent_version,r.update_requested,r.agent_runtime FROM schedule_runner r
    WHERE EXISTS(SELECT 1 FROM agent_identity i WHERE i.host=r.host AND i.channel=r.channel)=${Number(enterprise)}`;
  db.exec(readFileSync(new URL('./drizzle/0009_host_boot.sql',import.meta.url),'utf8'));
  db.exec(`INSERT INTO host_boot(host,boot)
    SELECT i.host,MAX(json_extract(i.payload,'$.system.boot'))
    FROM runner_inventory i JOIN (${registeredRunners}) r ON r.host=i.host AND r.channel=i.channel
    WHERE r.last_seen>=i.received AND json_type(i.payload,'$.system.boot')='integer'
      AND json_extract(i.payload,'$.system.boot') BETWEEN 1 AND i.received
    GROUP BY i.host
    ON CONFLICT(host) DO UPDATE SET boot=MAX(host_boot.boot,excluded.boot)`);
  db.exec(`CREATE TABLE IF NOT EXISTS patch_exception(channel TEXT,package TEXT COLLATE NOCASE,host_group TEXT,reason TEXT,expires INTEGER,PRIMARY KEY(channel,package,host_group));
    CREATE TABLE IF NOT EXISTS offer_history(host TEXT,channel TEXT,package TEXT,version TEXT,installed TEXT,first_seen INTEGER,last_seen INTEGER,resolved INTEGER,security INTEGER);
    CREATE TABLE IF NOT EXISTS pilot_gate(run_id TEXT PRIMARY KEY REFERENCES schedule_run(id),state TEXT NOT NULL);
    CREATE UNIQUE INDEX IF NOT EXISTS open_offer ON offer_history(host,channel,package,version) WHERE resolved IS NULL;`);
  const trivy = vulnerabilities(db,centralTrivy);
  const inventory = inventories(db,hosts,clock,registeredRunners);
  const patches = patchManagement(db,registeredRunners,clock);
  const packages = packageInventory(db);
  const channelFor = (action, host) => action === 'reboot'
    ? (host.os === 'Linux' ? 'linux' : 'windows-update') : action;

  transaction(()=>{
    const columns=query('PRAGMA table_info(schedule_plan)').all().map(row=>row.name);
    if (!columns.includes('membership')) db.exec('ALTER TABLE schedule_plan ADD COLUMN membership TEXT');
    if (!columns.includes('pilots')) db.exec("ALTER TABLE schedule_plan ADD COLUMN pilots TEXT NOT NULL DEFAULT '[]'");
    db.exec(`CREATE TABLE IF NOT EXISTS schedule_pilot(run_id TEXT NOT NULL REFERENCES schedule_run(id),host TEXT NOT NULL,PRIMARY KEY(run_id,host));
      CREATE TABLE IF NOT EXISTS install_request(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL)`);
    for (const row of query('SELECT host,interval,next_due FROM trivy_scan WHERE interval IN (24,168)').all()) {
      const host=hosts().find(h=>h.id===row.host);
      if (host) {
        const due=row.next_due ?? clock();
        query('INSERT INTO schedule_plan(id,name,action,packages,targets,wall,repeat,window_minutes,parallel,next_due) VALUES(?,?,?,?,?,?,?,?,?,?)')
          .run(randomUUID(),'Trivy scan · '+host.name,'trivy','[]',JSON.stringify([{id:host.id,name:host.name,channel:'trivy'}]),wallTime(due),row.interval===24?'daily':'weekly',60,1,due);
      }
      query('UPDATE trivy_scan SET interval=0,next_due=NULL WHERE host=?').run(row.host);
    }
  });

  function planTargets(plan) {
    if (!plan.membership) return JSON.parse(plan.targets);
    const rule=JSON.parse(plan.membership), distros=rule.distribution && inventory.distributionByHost();
    const excluded=new Set(query('SELECT host FROM host_removal').all().map(row=>row.host));
    return hosts().filter(h=>!excluded.has(h.id) && h.group===rule.group && (!rule.site || h.site===rule.site) &&
      (!rule.env || h.env===rule.env) && (!distros || (distros.get(h.id) ?? 'Unknown')===rule.distribution) &&
      (plan.action==='reboot' || h.os===(['linux','trivy'].includes(plan.action)?'Linux':'Windows')))
      .map(h=>({id:h.id,name:h.name,channel:channelFor(plan.action,h)}));
  }

  const removing = host => Boolean(query('SELECT 1 FROM host_removal WHERE host=?').get(host));
  const blocking = host => Boolean(query("SELECT 1 FROM schedule_result WHERE host=? AND state IN ('running','unknown') LIMIT 1").get(host));
  const maintenanceRunning = host => Boolean(query("SELECT 1 FROM schedule_result WHERE host=? AND state='running' AND channel<>'trivy' LIMIT 1").get(host));

  function rebootRequiredHosts() {
    const rows = query(`
      WITH required AS (
        SELECT q.host, MAX(q.finished) AS reported
        FROM schedule_result q JOIN schedule_run r ON r.id=q.run_id
        WHERE r.action<>'reboot' AND json_type(q.report,'$.reboot')='true'
        GROUP BY q.host
      )
      SELECT required.host FROM required
      WHERE NOT EXISTS (
        SELECT 1 FROM schedule_result q JOIN schedule_run r ON r.id=q.run_id
        WHERE q.host=required.host AND r.action='reboot' AND q.state='verified' AND q.finished>required.reported
      ) AND NOT EXISTS (
        SELECT 1 FROM host_boot b WHERE b.host=required.host AND b.boot>required.reported
      )`).all();
    const recorded = new Set(rows.map(row=>row.host));
    return hosts().filter(host=>recorded.has(host.id)).map(host=>host.id);
  }

  function verificationState(row, now) {
    if (row.inventory_scan_started_at!=null) return 'scanning';
    if (row.inventory_scan_requested!=null || row.inventory_scan_offered_at!=null) return 'requested';
    if (row.inventory_scan_error_at>row.finished) return 'failed';
    if (row.inventory_received<=row.finished || row.inventory_received==null) return 'needed';
    if (now-row.inventory_received>inventoryMaxAge) return 'needed';
    return row.inventory_state==='ok' && row.inventory_truncated!==1 ? 'fresh' : 'incomplete';
  }

  function rolloutStatuses(now) {
    const scans = inventory.dashboard({rollout:true}).details;
    const runners = Map.groupBy(listRunners(),row=>row.host);
    const restarts = new Set(rebootRequiredHosts());
    const boots = new Map(query('SELECT host,boot FROM host_boot').all().map(row=>[row.host,row.boot]));
    const work = Map.groupBy(query(`SELECT q.host,q.state,q.finished,i.received AS inventory_received,
      i.update_state AS inventory_state,i.scan_requested AS inventory_scan_requested,i.scan_started_at AS inventory_scan_started_at,i.scan_offered_at AS inventory_scan_offered_at,
      i.scan_error AS inventory_scan_error,i.scan_error_at AS inventory_scan_error_at,
      json_extract(i.payload,'$.truncated') AS inventory_truncated
      FROM schedule_result q LEFT JOIN runner_inventory i ON i.host=q.host AND i.channel=q.channel
      WHERE q.state IN ('running','unknown')`).all(),row=>row.host);
    const latest = Map.groupBy(query(`
      SELECT host,channel,state,finished,action,report FROM (
        SELECT q.host,q.channel,q.state,q.finished,r.action,q.report,ROW_NUMBER() OVER (
          PARTITION BY q.host,r.action ORDER BY q.finished DESC,r.due DESC,r.rowid DESC
        ) AS position
        FROM schedule_result q JOIN schedule_run r ON r.id=q.run_id
        WHERE r.action<>'trivy' AND q.state IN ('installed','verified','noop','failed','action','missed')
      ) WHERE position=1`).all(),row=>row.host);
    const timeout = contactThreshold(workspace())*3600000;
    const gates=new Map(query(`SELECT q.host,g.state FROM pilot_gate g JOIN schedule_run r ON r.id=g.run_id
      JOIN schedule_result q ON q.run_id=g.run_id JOIN schedule_plan p ON p.id=r.plan_id
      WHERE g.state='pending' OR (g.state='paused' AND p.cancelled=1 AND p.deleted=0)
      ORDER BY r.due`).all().map(row=>[row.host,row.state]));
    const statuses = scans.map(scan=>{
      const agents = (runners.get(scan.id) ?? []).filter(row=>scan.os==='Linux' ? row.channel==='linux' : windows.includes(row.channel));
      const required = scan.os==='Linux' ? 'linux' : 'windows-update';
      const active = work.get(scan.id) ?? [];
      const last = latest.get(scan.id) ?? [];
      const unresolved = last.filter(row=>['failed','action','missed'].includes(row.state) &&
        agents.some(agent=>agent.channel===row.channel) &&
        (row.action==='reboot' ? (boots.get(scan.id) ?? 0)<=row.finished : (scan.cleanScans[row.channel] ?? 0)<=row.finished));
      const issue = unresolved.find(row=>row.state==='failed') ?? unresolved[0];
      let reportedError = '';
      if (issue?.report) {
        try { reportedError = JSON.parse(issue.report)?.message || ''; } catch {}
      }
      const status = (state,reason,verified=null,nextAction='') => ({
        host:scan.id,os:scan.os,state,reason,verified,pilotGate:gates.get(scan.id),reportedOsVersion:scan.reportedOsVersion,
        reportedOsName:scan.reportedOsName,nextAction,
        offers:scan.offers,awaitingScan:scan.awaitingScan,inventoryIssues:scan.inventoryIssues,inventoryEvidence:scan.inventoryEvidence,
        error:state==='Verified' ? '' : [
          reason,
          reportedError && reportedError !== reason ? reportedError : '',
          scan.awaitingScan ? 'Some update offers are from an earlier or incomplete report.' : ''
        ].filter(Boolean).join(' ')
      });
      const interrupted=active.find(row=>row.state==='unknown');
      if (interrupted) {
        const evidence=verificationState(interrupted,now);
        const messages={
          failed:['The latest inventory scan failed.','Queue another inventory scan'],
          fresh:['A complete inventory is ready for review.','Review inventory and confirm the host is idle before release'],
          scanning:['Scan requested · awaiting report.','Wait for the inventory report'],
          requested:['Inventory scan queued.','Wait for agent contact'],
          incomplete:['The latest inventory report is incomplete.','Queue another inventory scan'],
          needed:['A current inventory is required.','Queue an inventory scan']
        };
        const [reason,next]=messages[evidence];
        return status('Verification pending',reason+' Maintenance remains paused.',null,next);
      }
      if (active.some(row=>row.state==='running')) return status('Maintenance in progress','A maintenance job is running.');
      if (!agents.length) return status('Planned','No agent is registered.');
      if (restarts.has(scan.id)) return status('Restart required','The agent reported a pending restart.',null,'Schedule a restart');
      if (unresolved.some(row=>row.state==='failed')) return status('Failed','A maintenance job failed.');
      if (unresolved.length) return status('Action required','A maintenance job needs attention.');
      if (!agents.some(row=>row.channel===required)) return status('Action required','The required operating system agent is missing.');
      if (agents.some(row=>row.last_seen && now-row.last_seen>timeout)) return status('Action required','An agent has stopped reporting.',null,'Check agent connectivity');
      if (!agents.some(row=>row.last_seen)) return status('Awaiting first contact','No registered agent has contacted Patchplan yet.');
      if (scan.scanFailed) return status('Action required','A patch inventory scan could not be completed.',null,'Review the scan error and queue another scan');
      if (scan.status==='pending') return !scan.currentOffers ? status('Awaiting inventory','Review the reported offers after a complete inventory.',null,'Queue an inventory scan') :
        status('Action required','Patch updates are available.',null,'Review available updates');
      if (scan.complete && agents.every(row=>row.last_seen)) {
        return status('Verified','All expected channels have current inventory and report no updates.',
          Math.max(...scan.inventoryEvidence.map(item=>item.received ?? 0)));
      }
      if (agents.some(row=>!row.last_seen)) return status('Awaiting first contact','A registered channel has yet to contact Patchplan.');
      return status('Awaiting inventory','A complete and current patch inventory is required.',null,'Queue an inventory scan');
    });
    return {statuses,rebootRequired:[...restarts]};
  }

  function finalizeRemoval(request, now, forced = false) {
    const row=query('SELECT revision,payload FROM rollout_workspace WHERE id=1').get();
    const workspace=JSON.parse(row.payload);
    workspace.hosts=workspace.hosts.filter(host=>host.id!==request.host);
    (workspace.history ??= []).unshift({time:new Date(now).toISOString(),title:forced?'Host force-removed':'Host removed',detail:request.hostname});
    query('UPDATE rollout_workspace SET revision=revision+1,payload=? WHERE id=1').run(JSON.stringify(workspace));
    for (const table of ['schedule_runner','agent_identity','agent_enrollment','runner_inventory','host_boot','trivy_scan','offer_history','host_agent_event']) {
      query('DELETE FROM '+table+' WHERE host=?').run(request.host);
    }
    const affected=query(`SELECT p.id,p.targets FROM schedule_plan p WHERE p.deleted=0
      AND EXISTS(SELECT 1 FROM json_each(p.targets) t WHERE json_extract(t.value,'$.id')=?)`).all(request.host);
    for (const plan of affected) {
      const remaining=JSON.parse(plan.targets).filter(target=>target.id!==request.host);
      query(`UPDATE schedule_plan SET targets=?, revision=revision+1,
        cancelled=CASE WHEN ?=0 AND membership IS NULL THEN 1 ELSE cancelled END,
        next_due=CASE WHEN ?=0 AND membership IS NULL THEN NULL ELSE next_due END WHERE id=?`)
        .run(JSON.stringify(remaining),remaining.length,remaining.length,plan.id);
    }
    query('UPDATE host_removal SET finished=? WHERE id=?').run(now,request.id);
  }

  function requestRemoval(body, now) {
    return transaction(()=>{
      const previous=query('SELECT id,finished FROM host_removal WHERE host=?').get(text(body.host,80));
      if (previous) return previous;
      const host=hosts().find(h=>h.id===body.host);
      requireValue(host && body.confirmed===true,'Select a host and confirm its removal.');
      requireValue(!blocking(host.id),'This host has running or unconfirmed maintenance. Resolve it before requesting removal.');
      const id=randomUUID();
      query('INSERT INTO host_removal(id,host,hostname,requested) VALUES(?,?,?,?)').run(id,host.id,host.name,now);
      const channels=query('SELECT channel FROM schedule_runner WHERE host=? ORDER BY channel').all(host.id);
      for (const {channel} of channels) {
        query("INSERT INTO host_removal_channel(removal_id,channel,state,updated) VALUES(?,?,'waiting',?)").run(id,channel,now);
      }
      query('DELETE FROM agent_enrollment WHERE host=?').run(host.id);
      query("UPDATE schedule_result SET state='cancelled',finished=? WHERE host=? AND state='waiting'").run(now,host.id);
      if (!channels.length) finalizeRemoval({id,host:host.id,hostname:host.name},now);
      return {id,finished:channels.length?null:now};
    });
  }

  function forceRemoval(body, now) {
    return transaction(()=>{
      const request=query('SELECT * FROM host_removal WHERE host=?').get(text(body.host,80));
      requireValue(request && body.confirmed===true && body.removalId===request.id,
        'Open the pending removal and confirm that the host should be removed without agent confirmation.');
      if (request.finished!==null) return {finished:request.finished};
      requireValue(!blocking(request.host),'This host has running or unconfirmed maintenance. Resolve it before forcing removal.');
      query(`UPDATE schedule_result SET state='cancelled',finished=?,reservation=NULL,reservation_expires=NULL
        WHERE host=? AND state='waiting'`).run(now,request.host);
      query(`UPDATE host_removal_channel SET state='abandoned',detail='Agent cleanup not confirmed',updated=?
        WHERE removal_id=? AND state<>'done'`).run(now,request.id);
      finalizeRemoval(request,now,true);
      return {finished:now};
    });
  }

  function confirmLocalRemoval(body, now) {
    return transaction(()=>{
      const request=query('SELECT * FROM host_removal WHERE host=?').get(text(body.host,80));
      requireValue(request && body.confirmed===true,'Select a pending host removal and confirm local cleanup.');
      const channelId=text(body.channel,30);
      const channel=query('SELECT state FROM host_removal_channel WHERE removal_id=? AND channel=?')
        .get(request.id,channelId);
      requireValue(channel && ['sent','failed','done'].includes(channel.state),
        'Only a dispatched removal can be confirmed manually.');
      if (request.finished || channel.state==='done') return {finished:request.finished};
      requireValue(!blocking(request.host),'This host has running or unconfirmed maintenance.');
      query("UPDATE host_removal_channel SET state='done',detail='Confirmed by administrator',updated=? WHERE removal_id=? AND channel=?")
        .run(now,request.id,channelId);
      const pending=query("SELECT 1 FROM host_removal_channel WHERE removal_id=? AND state<>'done' LIMIT 1").get(request.id);
      if (!pending) finalizeRemoval(request,now);
      return {finished:pending?null:now};
    });
  }

  function removalPoll(runner, now, body, request) {
    if (request.finished) return {job:null};
    const channel=query('SELECT state FROM host_removal_channel WHERE removal_id=? AND channel=?').get(request.id,runner.channel);
    if (!channel || channel.state==='done') return {job:null};
    const result=body.removalResult;
    if (result !== undefined) {
      requireValue(result?.id===request.id && ['sent','failed'].includes(channel.state) && typeof result.ok==='boolean',
        'No matching agent removal request.');
      query('UPDATE host_removal_channel SET state=?,detail=?,updated=? WHERE removal_id=? AND channel=?')
        .run(result.ok?'done':'failed',result.ok?'':text(result.detail,240),now,request.id,runner.channel);
      const pending=query("SELECT 1 FROM host_removal_channel WHERE removal_id=? AND state<>'done' LIMIT 1").get(request.id);
      if (!pending) finalizeRemoval(request,now);
      return {job:null,accepted:true};
    }
    if (body.supportsRemoval !== true) {
      if (channel.state==='waiting') query("UPDATE host_removal_channel SET state='upgrade',updated=? WHERE removal_id=? AND channel=?")
        .run(now,request.id,runner.channel);
      return {job:null};
    }
    if (blocking(runner.host)) return {job:null};
    if (['waiting','upgrade'].includes(channel.state)) {
      query("UPDATE host_removal_channel SET state='sent',updated=? WHERE removal_id=? AND channel=?")
        .run(now,request.id,runner.channel);
    }
    return {job:null,removal:{id:request.id}};
  }

  function removalList() {
    return query(`SELECT r.id,r.host,r.hostname,r.requested,r.finished,c.channel,c.state,c.detail,c.updated
      FROM host_removal r LEFT JOIN host_removal_channel c ON c.removal_id=r.id
      WHERE r.finished IS NULL ORDER BY r.requested DESC,c.channel`).all();
  }

  function planValues(body, now, existing, immediate = false) {
    const candidates = hosts();
    const distros = body.distribution ? inventory.distributionByHost() : null;
    const inDistribution = host => !distros || (distros.get(host.id) ?? 'Unknown')===body.distribution;
    const name = text(body.name, 160);
    const action = body.action, wall = body.wall, repeat = body.repeat;
    const window = body.window, parallel = body.parallel, hostDelay = body.hostDelay ?? existing?.host_delay_minutes ?? 0;
    requireValue(name && operations.includes(action), 'Enter a job name and action.');
    const needsStart = !existing || existing.next_due !== null || body.reschedule === true;
    const first = immediate ? now : needsStart && typeof wall === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(wall) ? wallToInstant(wall) : null;
    requireValue(immediate || !needsStart || first !== null && first > now, 'Enter a valid future start time in '+timeZone+'.');
    requireValue(['once','daily','weekly'].includes(repeat), 'Select a valid recurrence.');
    requireValue(Number.isInteger(window) && window >= 5 && window <= 720, 'The start window must be 5–720 minutes.');
    requireValue(Number.isInteger(parallel) && parallel >= 1 && parallel <= 100, 'The concurrency limit must be 1–100.');
    requireValue(Number.isInteger(hostDelay) && hostDelay >= 0 && hostDelay <= 1440, 'Host start delay must be between 0 and 1,440 minutes.');
    const packages = packageSelection(action, body.packages);
    requireValue(['reboot','trivy'].includes(action) || packages.length || body.all === true, 'Enter packages or KBs, or confirm that all available updates should be installed.');
    requireValue(action !== 'reboot' || !needsStart || body.confirmReboot === true, 'Confirm that the job may restart the hosts.');
    const excluded = new Set(query('SELECT host FROM host_removal').all().map(row=>row.host));
    let targets;
    if (body.scope === 'selected' && Array.isArray(body.targets)) {
      const selected = new Set(body.targets);
      targets = candidates.filter(h => selected.has(h.id));
      requireValue(targets.every(inDistribution), 'A selected host no longer matches the distribution.');
      requireValue(targets.length === selected.size, 'One of the hosts is no longer in the inventory.');
    } else if (body.scope === 'group') {
      requireValue(typeof body.group === 'string' && body.group.length && typeof body.site === 'string' && typeof body.env === 'string',
        'Select a host group and valid environment filters.');
      targets = candidates.filter(h => inDistribution(h) && h.group === body.group && (!body.site || h.site === body.site) && (!body.env || h.env === body.env) &&
        (action === 'reboot' || h.os === (['linux','trivy'].includes(action) ? 'Linux' : 'Windows')) && !excluded.has(h.id));
    } else throw new InputError('Select individual hosts or a host group.');
    requireValue(!targets.some(target=>excluded.has(target.id)), 'A target host is being removed. Exclude it from this schedule.');
    requireValue(targets.length && targets.length <= 10000, 'Select between 1 and 10,000 hosts.');
    requireValue(action === 'reboot' || targets.every(h => h.os === (['linux','trivy'].includes(action) ? 'Linux' : 'Windows')),
      'The selected hosts do not match the operating system for this action.');
    const snapshot = targets.map(h => ({ id:h.id, name:h.name, channel:channelFor(action,h) }));
    const pilots=body.pilots ?? [];
    requireValue(Array.isArray(pilots) && pilots.every(id=>targets.some(h=>h.id===id)) &&
      (!pilots.length || (patchChannels.includes(action) && pilots.length<targets.length && !body.dynamic)), 'Select pilot hosts within a fixed rollout and leave at least one production host.');
    requireValue(!body.dynamic || (body.scope==='group' && repeat!=='once'),'Dynamic membership requires a recurring group schedule.');
    const membership=body.dynamic?JSON.stringify({group:body.group,site:body.site,env:body.env,distribution:body.distribution || ''}):null;
    return [membership,JSON.stringify([...new Set(pilots)]),name,action,JSON.stringify(packages),JSON.stringify(snapshot),needsStart ? wall : existing.wall,
      repeat,window,parallel,hostDelay,needsStart ? first : null];
  }

  function addPlan(body, now, immediate = false) {
    const fields = planValues(body,now,undefined,immediate);
    const id = randomUUID();
    query('INSERT INTO schedule_plan (id,membership,pilots,name,action,packages,targets,wall,repeat,window_minutes,parallel,host_delay_minutes,next_due) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)')
      .run(id,...fields);
    return { id };
  }

  function planPatch(body, now) {
    const {channel, package:packageId, when, selected, requestId} = body;
    const distribution = text(body.distribution,120);
    requireValue(patchChannels.includes(channel) && isPatchPackage(channel,packageId), 'The patch has no unambiguous package ID.');
    requireValue(when === 'now' || when === 'scheduled', 'Choose an immediate or scheduled start.');
    requireValue(typeof requestId === 'string' && /^[a-f0-9-]{36}$/.test(requestId), 'Invalid job ID.');
    requireValue(Array.isArray(selected) && selected.length > 0 && selected.length <= 10000 &&
      selected.every(item=>typeof item?.host === 'string' && typeof item?.version === 'string'), 'Select at least one host.');
    const expected = new Map(selected.map(item=>[item.host,item.version]));
    requireValue(expected.size===selected.length, 'The same host was selected more than once.');
    const fingerprint = digest(JSON.stringify([channel,packageId,when,body.wall,body.parallel,...(distribution ? [distribution] : []),
      [...expected].sort(([a],[b])=>a.localeCompare(b))])).toString('hex');
    return transaction(() => {
      const earlier = query('SELECT fingerprint,plan_id FROM patch_management_request WHERE id=?').get(requestId);
      if (earlier) {
        if (earlier.fingerprint !== fingerprint) throw new InputError('The job has already been submitted. Reopen the patch to schedule another job.',409);
        return {id:earlier.plan_id};
      }
      const offers = patches.selected(channel,packageId,[...expected.keys()],distribution);
      if (offers.length !== expected.size || offers.some(item=>!item.selectable || item.version!==expected.get(item.host))) {
        throw new InputError('A patch report or agent registration has changed. Reload the patch list and select the hosts again.',409);
      }
      const immediate = when==='now';
      const plan = addPlan({
        name:packageId,action:channel,packages:packageId,scope:'selected',targets:[...expected.keys()],
        wall:immediate?wallTime(now):body.wall,repeat:'once',window:60,parallel:body.parallel
      },now,immediate);
      query('INSERT INTO patch_management_request (id,fingerprint,plan_id) VALUES (?,?,?)').run(requestId,fingerprint,plan.id);
      return plan;
    });
  }

  function editPlan(body, now) {
    return transaction(() => {
      const current = existingPlan(body.id);
      requireRevision(current,body.revision);
      const fields = planValues(body,now,current);
      const cancelled = fields.at(-1) === null ? current.cancelled : 0;
      query(`UPDATE schedule_plan SET membership=?,pilots=?,name=?,action=?,packages=?,targets=?,wall=?,repeat=?,window_minutes=?,parallel=?,host_delay_minutes=?,
        next_due=?,cancelled=?,revision=revision+1 WHERE id=?`).run(...fields,cancelled,current.id);
      return {id:current.id};
    });
  }

  function endPlan(body, now, deleting) {
    return transaction(() => {
      const plan = existingPlan(body.id);
      if (deleting || body.revision !== undefined) requireRevision(plan,body.revision);
      query('UPDATE schedule_plan SET cancelled=1,deleted=?,next_due=NULL,revision=revision+1 WHERE id=?').run(deleting ? 1 : 0,plan.id);
      query("UPDATE schedule_result SET state='cancelled',finished=? WHERE state='waiting' AND run_id IN (SELECT id FROM schedule_run WHERE plan_id=?)")
        .run(now,plan.id);
      return {ok:true};
    });
  }

  function tick(now = clock()) {
    transaction(() => {
      query(`UPDATE runner_inventory SET scan_requested=NULL,scan_started_at=NULL,scan_attempt=NULL,scan_offered_at=NULL,
        scan_error=CASE WHEN scan_started_at IS NULL THEN 'The agent did not confirm the scan start within 30 minutes.'
          ELSE 'The agent did not report inventory within 30 minutes of starting the scan.' END,scan_error_at=?
        WHERE COALESCE(scan_started_at,scan_offered_at)<?`).run(now,now-30*minute);
      query(`UPDATE schedule_result SET state='failed',finished=?,reservation=NULL,report=?
        WHERE state='running' AND channel='trivy' AND NOT EXISTS (
          SELECT 1 FROM trivy_scan s WHERE s.host=schedule_result.host AND s.lease=schedule_result.reservation AND s.expires>?
        )`).run(now,JSON.stringify({message:'Trivy scan expired before a result was received.'}),now);
      const interrupted=query(`UPDATE schedule_result SET state='unknown',finished=?,report=?
        WHERE state='running' AND channel<>'trivy' AND started<? RETURNING host,channel`)
        .all(now,JSON.stringify({message:'The agent provided no final result within 12 hours. Check the host before rescheduling.'}),now-12*60*minute);
      for (const row of interrupted) {
        queueInventory(row.host,row.channel,now);
      }
      query("UPDATE schedule_result SET state='missed',finished=? WHERE state='waiting' AND run_id IN (SELECT id FROM schedule_run WHERE deadline <= ?)").run(now,now);
      reviewPilots(now);
      const due = query('SELECT * FROM schedule_plan WHERE cancelled=0 AND deleted=0 AND next_due <= ?').all(now);
      if (!due.length) return;
      const excluded=new Set(query('SELECT host FROM host_removal').all().map(row=>row.host));
      const activeHosts=new Set(hosts().map(host=>host.id).filter(id=>!excluded.has(id)));
      for (const plan of due) {
        const targets=planTargets(plan).filter(target=>activeHosts.has(target.id));
        query('UPDATE schedule_plan SET next_due=?,revision=revision+1 WHERE id=?')
          .run(plan.repeat === 'once' ? null : nextDue(plan.wall,plan.repeat,now),plan.id);
        if (!targets.length) continue;
        const pilots=JSON.parse(plan.pilots);
        const pilotMissing=pilots.some(id=>!targets.some(target=>target.id===id));
        const starts = [plan.next_due];
        const duration = plan.window_minutes*minute;
        if (plan.repeat!=='once' && plan.next_due+duration<=now) {
          const openStart = nextDue(plan.wall,plan.repeat,now-duration);
          if (openStart>plan.next_due && openStart<=now) starts.push(openStart);
        }
        const insert = query('INSERT INTO schedule_result (run_id,host,hostname,channel,state,finished,target_order) VALUES (?,?,?,?,?,?,?)');
        for (const dueAt of starts) {
          const run = randomUUID(), deadline = dueAt+duration;
          query('INSERT INTO schedule_run (id,plan_id,due,deadline,name,action,packages,parallel,host_delay_minutes) VALUES (?,?,?,?,?,?,?,?,?)')
            .run(run,plan.id,dueAt,deadline,plan.name,plan.action,plan.packages,plan.parallel,plan.host_delay_minutes);
          if (pilots.length) query('INSERT INTO pilot_gate VALUES(?,?)').run(run,'pending');
          const orderedTargets=[...targets.filter(target=>pilots.includes(target.id)),...targets.filter(target=>!pilots.includes(target.id))];
          for (const [targetOrder,target] of orderedTargets.entries()) {
            insert.run(run,target.id,target.name,target.channel,pilotMissing?'action':deadline>now?'waiting':'missed',deadline>now&&!pilotMissing?null:now,targetOrder);
            if (pilots.includes(target.id)) query('INSERT INTO schedule_pilot VALUES(?,?)').run(run,target.id);
            if (pilotMissing) query("UPDATE schedule_result SET report=? WHERE run_id=? AND host=?").run(JSON.stringify({message:'Rollout paused because a pilot host is unavailable.'}),run,target.id);
          }
        }

      }
    });
  }

  function reviewPilots(now) {
    for (const gate of query("SELECT r.* FROM pilot_gate g JOIN schedule_run r ON r.id=g.run_id WHERE g.state='pending'").all()) {
      const bad=query(`SELECT 1 FROM schedule_pilot p JOIN schedule_result q ON q.run_id=p.run_id AND q.host=p.host
        WHERE p.run_id=? AND q.state IN ('failed','action','unknown','missed','cancelled') LIMIT 1`).get(gate.id);
      if (bad || gate.deadline<=now) {
        query("UPDATE pilot_gate SET state='paused' WHERE run_id=?").run(gate.id);
        query("UPDATE schedule_plan SET cancelled=1,next_due=NULL,revision=revision+1 WHERE id=? AND deleted=0").run(gate.plan_id);
        query("UPDATE schedule_result SET state='action',finished=?,reservation=NULL,reservation_expires=NULL,report=? WHERE run_id=? AND state='waiting'")
          .run(now,JSON.stringify({message:'Rollout paused. Review pilot results and schedule a new start.'}),gate.id);
      } else {
        const waiting=query(`SELECT 1 FROM schedule_run r WHERE r.id=? AND EXISTS(SELECT 1 FROM schedule_pilot p JOIN schedule_result pilot ON pilot.run_id=p.run_id AND pilot.host=p.host
              LEFT JOIN runner_inventory i ON i.host=p.host AND i.channel=pilot.channel
              WHERE p.run_id=r.id AND (pilot.state NOT IN ('verified','installed','noop') OR i.received IS NULL OR i.received<=pilot.finished
                OR i.update_state<>'ok' OR i.scan_error_at IS NOT NULL OR json_extract(i.payload,'$.truncated')=1 OR (json_array_length(r.packages)=0 AND i.total>0)
                OR EXISTS(SELECT 1 FROM json_each(i.payload,'$.updates') u JOIN json_each(r.packages) k
                  ON lower(k.value) IN (lower(json_extract(u.value,'$.id')),lower(json_extract(u.value,'$.name'))))
                OR (json_extract(pilot.report,'$.reboot')=1 AND COALESCE(json_extract(i.payload,'$.system.boot'),0)<=pilot.finished)))`).get(gate.id);
        if (!waiting) query("UPDATE pilot_gate SET state='released' WHERE run_id=?").run(gate.id);
      }
    }
  }

  function nextJob(host,channel,now) {
      return query(`
        SELECT q.run_id,r.action,r.packages,r.deadline FROM schedule_result q
        JOIN schedule_run r ON r.id=q.run_id
        WHERE q.host=? AND q.channel=? AND q.state='waiting' AND r.deadline>?
          AND (r.host_delay_minutes=0 OR NOT EXISTS (SELECT 1 FROM schedule_result earlier WHERE earlier.run_id=q.run_id AND earlier.target_order<q.target_order AND earlier.started IS NULL))
          AND (r.host_delay_minutes=0 OR q.target_order=0 OR COALESCE((SELECT MAX(earlier.started) FROM schedule_result earlier WHERE earlier.run_id=q.run_id AND earlier.target_order<q.target_order),0)+r.host_delay_minutes*60000<=?)
          AND (EXISTS(SELECT 1 FROM schedule_pilot p WHERE p.run_id=r.id AND p.host=q.host)
            OR NOT EXISTS(SELECT 1 FROM pilot_gate g WHERE g.run_id=r.id AND g.state<>'released'))
          AND NOT EXISTS (SELECT 1 FROM schedule_result active WHERE active.host=q.host
            AND (active.state IN ('running','unknown') OR (active.state='waiting' AND active.reservation_expires>?)))
          AND (SELECT count(*) FROM schedule_result active WHERE active.run_id=q.run_id
            AND (active.state IN ('running','unknown') OR (active.state='waiting' AND active.reservation_expires>?))) < r.parallel
        ORDER BY r.due,r.id LIMIT 1
      `).get(host,channel,now,now,now,now);
  }

  function poll(runner, now, body) {
    tick(now);
    return transaction(() => {
      query('UPDATE schedule_runner SET last_seen=? WHERE host=? AND channel=?').run(now,runner.host,runner.channel);
      const removal=query('SELECT * FROM host_removal WHERE host=?').get(runner.host);
      if (removal) {
        if (body.claim !== undefined) return {accepted:false};
        return removalPoll(runner,now,body,removal);
      }
      if (body.claim !== undefined) return confirmReservation(runner, now, body.claim);
      const hasResult=body.inventory!==undefined || body.inventoryFailure!==undefined;
      const attempt=inventoryAttempt(runner);
      if (body.inventoryStart!==undefined) {
        const accepted=Boolean(!hasResult && attempt?.scan_attempt && body.inventoryStart===attempt.scan_attempt);
        if (accepted) query(`UPDATE runner_inventory SET scan_started_at=COALESCE(scan_started_at,?)
          WHERE host=? AND channel=?`).run(now,runner.host,runner.channel);
        return {job:null,inventoryStartAccepted:accepted};
      }
      if (hasResult && (body.inventoryAttempt!==undefined || body.inventoryAttemptProtocol===true || attempt?.scan_attempt) &&
          (!attempt?.scan_attempt || body.inventoryAttempt!==attempt.scan_attempt || attempt.scan_started_at==null)) {
        return {job:null,inventoryAccepted:false,inventorySuperseded:true};
      }
      let inventoryAccepted, inventoryFailureRecorded;
      if (hasResult) {
        const snapshot=body.inventory===undefined ? null : normalizeInventory(body.inventory);
        if (snapshot && body.inventoryFailure===undefined) {
          inventory.save(runner,snapshot,now);
          recordAgentEvent(runner,now,'inventory',['Inventory: '+snapshot.updateState,...snapshot.notes].join('\n'));
          inventoryAccepted=true;
        } else {
          const failure=body.inventory===undefined ? text(body.inventoryFailure,900) : '';
          const message=failure ? 'The agent could not complete the package inventory scan: '+failure :
            'Inventory report rejected: the submitted data does not match the inventory format.';
          inventory.fail(runner,message,now);
          recordAgentEvent(runner,now,'inventory failure',message);
          inventoryAccepted=false;
          inventoryFailureRecorded=true;
        }
      }
      if (body.agentRecovery?.journalInvalid===true && runner.channel==='linux' && runner.agent_runtime==='go') {
        query(`UPDATE schedule_result SET state='unknown',finished=?,reservation=NULL,reservation_expires=NULL,report=?
          WHERE host=? AND channel='linux' AND state='running'`)
          .run(now,JSON.stringify({message:'The Go agent could not read its local job journal after restarting. Refresh the host inventory and verify the interrupted operation.'}),runner.host);
        queueInventory(runner.host,runner.channel,now);
      }
      const inventoryFields = { inventoryDue:inventory.due(runner,now,body), inventoryAccepted, inventoryFailureRecorded };
      if (inventoryAccepted) reviewPilots(now);
      const candidate=nextJob(runner.host,runner.channel,now);
      const patchBlocked=candidate && patchChannels.includes(candidate.action) &&
        (!inventory.patchReady(runner,now) || inventoryFields.inventoryDue && !inventoryAccepted);
      if (!candidate || patchBlocked) {
        if (inventoryFields.inventoryDue && !hasResult) {
          if (body.inventoryAttemptProtocol===true) inventoryFields.inventoryAttempt=offerInventory(runner,now);
          else query(`UPDATE runner_inventory SET scan_offered_at=COALESCE(scan_offered_at,?),scan_started_at=COALESCE(scan_started_at,?)
            WHERE host=? AND channel=? AND scan_requested IS NOT NULL`).run(now,now,runner.host,runner.channel);
        }
        return {job:null,...inventoryFields};
      }
      const job={id:candidate.run_id,action:candidate.action,packages:JSON.parse(candidate.packages),deadline:candidate.deadline};
      if (patchChannels.includes(job.action)) {
        const group=hosts().find(h=>h.id===runner.host)?.group ?? '';
        const excluded=query('SELECT package FROM patch_exception WHERE channel=? AND host_group=? AND expires>? ORDER BY package').all(job.action,group,now).map(row=>row.package);
        if (excluded.length) {
          if (!body.packageExceptions || job.packages.some(p=>excluded.some(e=>e.toLowerCase()===p.toLowerCase()))) {
            query("UPDATE schedule_result SET state='action',finished=?,report=? WHERE run_id=? AND host=?").run(now,JSON.stringify({message:'Patch exception applies. Review the package list and agent capability.'}),job.id,runner.host);
            return {job:null,...inventoryFields};
          }
          job.excluded=excluded;
        }
      }
      if (body.reserveJob === true) {
        job.reservation=randomBytes(16).toString('hex');
        query("UPDATE schedule_result SET reservation=?,reservation_expires=? WHERE run_id=? AND host=?")
          .run(job.reservation,Math.min(now+2*minute,job.deadline),job.id,runner.host);
      } else {
        query("UPDATE schedule_result SET state='running',started=?,reservation=NULL,reservation_expires=NULL WHERE run_id=? AND host=?")
          .run(now,job.id,runner.host);
      }
      return {job,...inventoryFields};
    });
  }

  function confirmReservation(runner, now, claim) {
    const id=text(claim?.id,80), reservation=text(claim?.reservation,64);
    if (!/^[a-f0-9]{32}$/.test(reservation)) return {accepted:false};
    const pending=query(`SELECT r.action FROM schedule_result q JOIN schedule_run r ON r.id=q.run_id
      WHERE q.run_id=? AND q.host=? AND q.channel=? AND q.reservation=? AND q.state='waiting' AND q.reservation_expires>?`)
      .get(id,runner.host,runner.channel,reservation,now);
    if (pending && patchChannels.includes(pending.action) &&
        (!inventory.patchReady(runner,now) || inventory.due(runner,now,{}))) {
      query(`UPDATE schedule_result SET reservation=NULL,reservation_expires=NULL
        WHERE run_id=? AND host=? AND reservation=? AND state='waiting'`).run(id,runner.host,reservation);
      return {accepted:false};
    }
    const updated=query(`UPDATE schedule_result SET state='running',started=?,reservation_expires=NULL
      WHERE run_id=? AND host=? AND channel=? AND reservation=? AND state='waiting' AND reservation_expires>?`)
      .run(now,id,runner.host,runner.channel,reservation,now);
    if (updated.changes) return {accepted:true};
    // A reply may be lost after the confirmation commits. The same journaled
    // reservation can ask again without moving or starting any other job.
    return {accepted:Boolean(query(`SELECT 1 FROM schedule_result
      WHERE run_id=? AND host=? AND channel=? AND reservation=? AND state='running'`)
      .get(id,runner.host,runner.channel,reservation))};
  }

  function report(runner, body, now) {
    requireValue(['installed','verified','failed','action','noop','unknown'].includes(body.state), 'Invalid run result.');
    const run = query(`SELECT q.state,q.channel,r.action,q.report FROM schedule_result q JOIN schedule_run r ON r.id=q.run_id
      WHERE q.run_id=? AND q.host=?`).get(text(body.id, 80),runner.host);
    if (!run || run.channel !== runner.channel) throw new InputError('The agent has no such job.',404);
    const message = text(body.message,6000);
    requireValue(message, 'Provide result details.');
    requireValue(body.state !== 'verified' || run.action === 'reboot', 'Only restart jobs can report a verified restart.');
    const packageOutput = patchChannels.includes(run.action) && typeof body.packageOutput === 'string'
      ? body.packageOutput
        .replace(/\x1b\[[0-?]*[ -/]*[@-~]/g,'')
        .replace(/\b[a-z][a-z0-9+.-]*:\/\/[^\s<>"']+/gi,'[URL hidden]')
        .replace(/\x1b[^\r\n]*\x07/g,'')
        .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g,'')
        .replace(/\r\n?/g,'\n').trim().slice(-16000)
      : '';
    const detail = JSON.stringify({message, installed:text(body.installed,16000), reboot:body.reboot === true,
      ...(packageOutput ? {packageOutput} : {})});
    const alreadySaved = run.state === body.state && run.report === detail;
    if (!alreadySaved && !['running','unknown'].includes(run.state)) return {ok:true,stale:true};
    transaction(() => {
      if (!alreadySaved) {
        query('UPDATE schedule_result SET state=?,finished=?,report=? WHERE run_id=? AND host=?')
          .run(body.state,now,detail,body.id,runner.host);
        recordAgentEvent(runner,now,run.action==='reboot'?'restart':'installation',message);
      }
      query('UPDATE schedule_runner SET last_seen=? WHERE host=? AND channel=?').run(now,runner.host,runner.channel);
      if (!alreadySaved && body.state==='unknown') {
        queueInventory(runner.host,runner.channel,now);
      }
    });
    return { ok:true };
  }

  const listRunners = () => query(registeredRunners).all();

  function list() {
    const data = workspace();
    const excluded = new Set(query('SELECT host FROM host_removal').all().map(row=>row.host));
    const distros = inventory.distributionByHost();
    const hostInventory = data.hosts.map(({id,name,site,env,group,os})=>({id,name,site,env,group,os,distribution:distros.get(id) ?? 'Unknown',removing:excluded.has(id)}));
    const plans = query(`SELECT p.*,
      EXISTS(SELECT 1 FROM schedule_run r JOIN schedule_result q ON q.run_id=r.id WHERE r.plan_id=p.id AND q.state='waiting') AS waiting,
      EXISTS(SELECT 1 FROM schedule_run r JOIN schedule_result q ON q.run_id=r.id WHERE r.plan_id=p.id AND q.state='running') AS running
      FROM schedule_plan p WHERE p.deleted=0 ORDER BY p.rowid DESC LIMIT 300`).all().map(row=>{
      const targets=planTargets(row);
      return {
      ...row,
      status:row.cancelled ? 'cancelled' : row.next_due !== null ? 'active' : row.running ? 'running' : row.waiting ? 'waiting' : 'finished',
      packages:JSON.parse(row.packages), targetCount:targets.length, targetNames:targets.map(host=>host.name ?? hostInventory.find(item=>item.id===host.id)?.name), targets:undefined
      };
    });
    const runners = listRunners();
    const runs = query(`SELECT r.id,r.plan_id,r.due,r.deadline,r.name,r.action,(SELECT count(*) FROM schedule_pilot p WHERE p.run_id=r.id) AS pilotCount,(SELECT state FROM pilot_gate g WHERE g.run_id=r.id) AS gateState,(SELECT count(*) FROM schedule_result WHERE run_id=r.id) AS total,r.host_delay_minutes AS hostDelayMinutes,
      (SELECT count(*) FROM schedule_result WHERE run_id=r.id AND state='waiting') AS waiting,
      (SELECT count(*) FROM schedule_result WHERE run_id=r.id AND state='running') AS running,
      (SELECT count(*) FROM schedule_result WHERE run_id=r.id AND state IN ('installed','verified','noop','scanned')) AS done,
      (SELECT count(*) FROM schedule_result WHERE run_id=r.id AND state IN ('failed','action','unknown','missed')) AS issues
      ,(SELECT count(*) FROM schedule_result WHERE run_id=r.id AND state='cancelled') AS cancelled
      FROM schedule_run r ORDER BY r.due DESC,r.rowid DESC LIMIT 80`).all();
    return { inventory:hostInventory, plans, runners, runs, serverTime:clock(), contactThresholdHours:contactThreshold(data) };
  }

  function enrollmentEntry(auth, fingerprint, now) {
    const code = /^Bearer enroll-([a-f0-9]{64})$/.exec(auth ?? '')?.[1];
    if (!enterprise || !code || !fingerprint) return undefined;
    return query('SELECT * FROM agent_enrollment WHERE token_hash=? AND fingerprint=? AND expires>?')
      .get(digest(code),fingerprint,now);
  }

  function downloadHost(auth, fingerprint, channel) {
    const token = /^Bearer ([a-f0-9]{64})$/.exec(auth ?? '')?.[1];
    const entry = enterprise ? enrollmentEntry(auth,fingerprint,clock()) : token && query(
      `SELECT host,channel FROM schedule_runner r WHERE token_hash=? AND NOT EXISTS
        (SELECT 1 FROM agent_identity i WHERE i.host=r.host AND i.channel=r.channel)`).get(digest(token));
    const host = entry?.channel===channel && hosts().find(h=>h.id===entry.host &&
      (h.os==='Linux' ? channel==='linux' : windows.includes(channel)));
    if (!host || removing(host.id)) throw new InputError('Invalid credentials for the registered host and channel.',401);
    return host;
  }

  function runtimeHost(auth, fingerprint, channel) {
    const token = /^Bearer ([a-f0-9]{64})$/.exec(auth ?? '')?.[1];
    const runner = token && query('SELECT host,channel FROM schedule_runner WHERE token_hash=?').get(digest(token));
    const identity = runner && query('SELECT fingerprint FROM agent_identity WHERE host=? AND channel=?').get(runner.host,runner.channel);
    const host = runner?.channel===channel && hosts().find(item=>item.id===runner.host && item.os==='Linux');
    if (!host || removing(host.id) || (enterprise && (!fingerprint || identity?.fingerprint!==fingerprint)) || (!enterprise && identity)) {
      throw new InputError('Invalid credentials for the registered Linux host.',401);
    }
    return host;
  }

  function enroll(auth, fingerprint, now, channel) {
    return transaction(()=>{
      const entry=enrollmentEntry(auth,fingerprint,now);
      if (!entry || entry.channel!==channel || !hosts().some(h=>h.id===entry.host && (h.os==='Linux'?entry.channel==='linux':windows.includes(entry.channel))))
        throw new InputError('Enrollment code expired, was already used, or belongs to a different device.',401);
      const token=randomBytes(32).toString('hex');
      query('DELETE FROM agent_enrollment WHERE host=? AND channel=?').run(entry.host,entry.channel);
      query(`INSERT INTO agent_identity(host,channel,fingerprint) VALUES(?,?,?)
        ON CONFLICT(host,channel) DO UPDATE SET fingerprint=excluded.fingerprint`).run(entry.host,entry.channel,fingerprint);
      const runtime=entry.channel==='linux'?'python':'powershell';
      query(`INSERT INTO schedule_runner(host,channel,token_hash,last_seen,agent_runtime) VALUES(?,?,?,NULL,?)
        ON CONFLICT(host,channel) DO UPDATE SET token_hash=excluded.token_hash,last_seen=NULL,agent_version=NULL,update_requested=NULL,agent_runtime=excluded.agent_runtime`).run(entry.host,entry.channel,digest(token),runtime);
      query('DELETE FROM runner_inventory WHERE host=? AND channel=?').run(entry.host,entry.channel);
      return {token,host:entry.host,channel:entry.channel};
    });
  }

  function newerRelease(installed) {
    const valid = value=>typeof value==='string' && /^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(value);
    if (!valid(installed) || !valid(agentRelease)) return false;
    const versions = [agentRelease,installed].map(value=>value.split('.').map(Number));
    const difference = versions[0].map((part,index)=>part-versions[1][index]).find(value=>value!==0);
    return difference>0;
  }

  function goMigrationAvailable(runner) {
    return runner.channel==='linux' && runner.agent_runtime==='python' &&
      hosts().some(host=>host.id===runner.host&&host.os==='Linux') && typeof goRuntimeBundle==='function';
  }

  function api(path, method, body, auth, parameters, fingerprint = '', secure = false) {
    const now = clock();
    if (path === '/api/runner/enroll' && method === 'POST') return enroll(auth,fingerprint,now,body.channel);
    if (path === '/api/runner/poll' || path === '/api/runner/report' || path === '/api/runner/go-stage') {
      const token = /^Bearer ([a-f0-9]{64})$/.exec(auth ?? '')?.[1];
      const runner = token && query('SELECT host,channel,update_requested,agent_runtime FROM schedule_runner WHERE token_hash=?').get(digest(token));
      const identity=runner && query('SELECT fingerprint FROM agent_identity WHERE host=? AND channel=?').get(runner.host,runner.channel);
      if (!runner || (!enterprise && identity) || (enterprise && (!fingerprint || identity?.fingerprint!==fingerprint ||
          !hosts().some(h=>h.id===runner.host&&(h.os==='Linux'?runner.channel==='linux':windows.includes(runner.channel)))))) {
        throw new InputError('Invalid agent credentials.',401);
      }
      if (method !== 'POST') throw new InputError('Method not allowed.',405);
      if (path === '/api/runner/go-stage') {
        requireValue(secure && runner.channel==='linux' && hosts().some(host=>host.id===runner.host&&host.os==='Linux'),
          'Go agent staging requires an HTTPS registered Linux host.',403);
        requireValue(typeof goRuntimeBundle==='function' && typeof body.architecture==='string' &&
          ['amd64','arm64'].includes(body.architecture) && body.version===agentRelease && /^[a-f0-9]{64}$/.test(body.sha256 ?? ''),
          'Go agent staging metadata is invalid.');
        const expected=goRuntimeBundle(body.architecture,agentRelease);
        requireValue(expected.sha256===body.sha256,'Go agent artifact does not match the published image.',409);
        return {ok:true};
      }
      if (path.endsWith('/poll') && body.windowsRuntimeArtifact!==undefined) {
        requireValue(secure && windows.includes(runner.channel) &&
          hosts().some(host=>host.id===runner.host && host.os==='Windows') && !removing(runner.host),
          'The Windows runtime download requires a registered Windows channel over HTTPS.',403);
        requireValue(typeof windowsRuntimeArtifact==='function' && /^[a-f0-9]{64}$/.test(body.windowsRuntimeArtifact),
          'Invalid Windows runtime manifest.');
        return windowsRuntimeArtifact(body.windowsRuntimeArtifact);
      }
      if (path.endsWith('/poll') && body.windowsJournalBlocked!==undefined) {
        requireValue(windows.includes(runner.channel) && ['unreadable','conflict'].includes(body.windowsJournalBlocked),
          'Invalid Windows journal status.');
        return transaction(()=>{
          const message=body.windowsJournalBlocked==='conflict'
            ? 'The Windows agent found both local job journals and paused maintenance. Preserve both journals for recovery.'
            : 'The Windows agent could not read its local job journal and paused maintenance. Preserve the journal for recovery.';
          query('UPDATE schedule_runner SET last_seen=? WHERE host=? AND channel=?').run(now,runner.host,runner.channel);
          inventory.fail(runner,message,now);
          return {ok:true};
        });
      }
      if (path.endsWith('/poll') && body.windowsRuntimeProbe===true) {
        requireValue(secure && windows.includes(runner.channel) &&
          hosts().some(host=>host.id===runner.host && host.os==='Windows') && !removing(runner.host),
          'The Windows runtime probe requires a registered Windows channel over HTTPS.',403);
        return {ok:true};
      }
      if (path.endsWith('/poll') && body.trivy!==undefined) {
        const scannerOS=runner.channel==='linux'?'Linux':centralTrivy && runner.channel==='windows-update'?'Windows':null;
        requireValue(scannerOS && hosts().some(host=>host.id===runner.host && host.os===scannerOS),
          centralTrivy ? 'A registered Linux or Windows Update agent is required.' : 'Trivy requires a registered Linux agent.');
        requireValue(!removing(runner.host),'The host is being removed.');
        if (body.trivy?.action==='claim') return transaction(()=>{
          if (maintenanceRunning(runner.host)) return {id:null};
          const job=centralTrivy && nextJob(runner.host,'trivy',now);
          const claim=trivy.claim(runner.host,now,Boolean(job));
          if (claim.id && job) {
            query("UPDATE schedule_result SET state='running',started=?,reservation=? WHERE run_id=? AND host=?")
              .run(now,claim.id,job.run_id,runner.host);
          }
          return claim;
        });
        if (centralTrivy && body.trivy?.action==='evidence') return transaction(()=>trivy.acceptEvidence(runner.host,body.trivy,now,scannerOS==='Windows'));
        if (!centralTrivy && body.trivy?.action==='report') return transaction(()=>trivy.save(runner.host,body.trivy,now));
        throw new InputError('Invalid Trivy scan operation.');
      }
      if (path.endsWith('/poll') && body.agentRuntime!==undefined) {
        const validRuntime=runner.channel==='linux' ? ['legacy','python','go'].includes(body.agentRuntime) : ['legacy','powershell'].includes(body.agentRuntime);
        requireValue(validRuntime,'Invalid agent runtime identifier for this channel.');
        query('UPDATE schedule_runner SET agent_runtime=? WHERE host=? AND channel=?').run(body.agentRuntime,runner.host,runner.channel);
        runner.agent_runtime=body.agentRuntime;
      }
      if (path.endsWith('/poll') && typeof body.agentVersion==='string' && /^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(body.agentVersion)) {
        const outdated = newerRelease(body.agentVersion);
        const keepMigrationRequest=runner.channel==='linux' && runner.agent_runtime==='python' && typeof goRuntimeBundle==='function';
        query(`UPDATE schedule_runner SET agent_version=?,last_seen=?,
          update_requested=CASE WHEN ? OR (? AND update_requested IS NOT NULL) THEN update_requested ELSE NULL END WHERE host=? AND channel=?`)
          .run(body.agentVersion,now,Number(outdated),Number(keepMigrationRequest),runner.host,runner.channel);
        if (body.checkAgentUpdate===true) {
          const host = hosts().find(item=>item.id===runner.host);
          const validChannel = host && (host.os==='Linux' ? runner.channel==='linux' : host.os==='Windows' && windows.includes(runner.channel));
          // Recovery is explicit and can never replace an agent during a running job.
          const recovery = body.journalRecovery===true && runner.update_requested!=null &&
            !query("SELECT 1 FROM schedule_result WHERE host=? AND state='running' LIMIT 1").get(runner.host);
          const offered = secure && validChannel && outdated && (autoUpdate || runner.update_requested!=null) &&
            !removing(runner.host) && (!blocking(runner.host) || recovery);
          if (!offered) return {update:null};
          if (runner.agent_runtime==='go') {
            const architecture=body.architecture;
            requireValue(runner.channel==='linux' && ['amd64','arm64'].includes(architecture) && typeof goRuntimeBundle==='function',
              'No Go runtime update is available for this host.');
            return {update:goRuntimeBundle(architecture,agentRelease)};
          }
          return {update:runtimeBundle(runner.channel,agentRelease)};
        }
      }
      if (body.checkAgentUpdate===true) throw new InputError('Invalid agent version.');
      if (path.endsWith('/report')) return report(runner,body,now);
      const reply = poll(runner,now,body);
      const migrationAllowed=secure && body.agentMigrationBridge===true && body.agentRuntime==='python' &&
        runner.channel==='linux' && hosts().some(host=>host.id===runner.host&&host.os==='Linux') &&
        typeof body.agentVersion==='string' && /^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(body.agentVersion) &&
        ['amd64','arm64'].includes(body.architecture) && typeof goRuntimeBundle==='function' &&
        (autoUpdate || runner.update_requested!=null) && !reply.job && !reply.removal && !reply.inventoryDue &&
        !removing(runner.host) && !blocking(runner.host);
      if (migrationAllowed) reply.goMigration=goRuntimeBundle(body.architecture,agentRelease);
      const scanCapability = centralTrivy ? body.trivyEvidence : body.trivyAvailable;
      if ((runner.channel==='linux' || centralTrivy && runner.channel==='windows-update') && typeof scanCapability==='boolean' && !reply.removal && !body.claim) {
        trivy.contact(runner.host,scanCapability,now);
        if (!reply.job && !reply.inventoryDue && !maintenanceRunning(runner.host) && (trivy.ready(runner.host,now) || centralTrivy && scanCapability && nextJob(runner.host,'trivy',now))) {
          reply.trivyDue=true;
          if (centralTrivy) reply.trivyMode='central';
        }
      }
      if (secure && runner.agent_runtime!=='go' && !reply.job && !reply.removal && !body.claim && newerRelease(body.agentVersion)
          && (autoUpdate || runner.update_requested!=null) && !blocking(runner.host) && !removing(runner.host)) reply.agentUpdateAvailable=true;
      return reply;
    }
    if (path === '/api/schedule/host-removal' && method === 'POST') {
      if (body.action==='force-removal') return forceRemoval(body,now);
      if (body.action==='confirm-local-removal') return confirmLocalRemoval(body,now);
      return requestRemoval(body,now);
    }
    if (path === '/api/schedule/host-removal' && method === 'GET') return {removals:removalList()};
    if (path === '/api/schedule/reboot-required' && method === 'GET') return {hostIds:rebootRequiredHosts()};
    if (path === '/api/schedule/rollout' && method === 'GET') return rolloutStatuses(now);
    if (path === '/api/schedule/package-inventory' && method==='GET') return packages(parameters);
    if (path === '/api/schedule/patches' && method === 'GET') return patches.list(parameters);
    if (path === '/api/schedule/patches/hosts' && method === 'GET') return {hosts:patches.targets(parameters)};
    if (path === '/api/schedule/exceptions') {
      if (method==='GET') return {rows:query('SELECT * FROM patch_exception WHERE expires>? ORDER BY expires').all(now)};
      const {channel,package:pkg,group,reason,expires}=body;
      requireValue(patchChannels.includes(channel) && isPatchPackage(channel,pkg) && typeof group==='string' && group && group.length<=200,'Select a valid package and host group.');
      if (body.remove===true) query('DELETE FROM patch_exception WHERE channel=? AND package=? AND host_group=?').run(channel,pkg,group);
      else {
        requireValue(hosts().some(h=>h.group===group) && typeof reason==='string' && reason.trim() && reason.length<=500 && Number.isSafeInteger(expires) && expires>now && expires<=now+366*86400000,'Provide an existing group, reason and future expiry.');
        requireValue(!hosts().filter(h=>h.group===group).some(h=>query("SELECT 1 FROM schedule_result WHERE host=? AND channel=? AND (state IN ('running','unknown') OR reservation_expires>?)").get(h.id,channel,now)),'Resolve or finish active maintenance before adding an exception.');
        query('INSERT OR REPLACE INTO patch_exception VALUES(?,?,?,?,?)').run(channel,pkg,group,reason.trim(),expires);
      }
      return {ok:true};
    }
    if (path === '/api/schedule/patches' && method === 'POST') return planPatch(body,now);
    if (path === '/api/schedule/vulnerabilities') {
      const runners = new Map(listRunners().filter(runner=>runner.channel==='linux' || runner.channel==='windows-update').map(runner=>[runner.host,runner.last_seen]));
      const excluded = new Set(query('SELECT host FROM host_removal').all().map(row=>row.host));
      const all = trivy.list(hosts(),runners,excluded,now);
      if (method==='GET') {
        const id=parameters.get('host');
        if (id && !all.some(host=>host.id===id)) throw new InputError('Host not found.',404);
        if (parameters.has('application')) {
          const report=id && trivy.detail(id);
          const index=parameters.get('application');
          const app=report?.platform==='windows' && /^\d+$/.test(index) && report.applications[Number(index)];
          if (!app || String(report.inventoryReceived)!==parameters.get('inventory')) throw new InputError('Inventory changed. Refresh and select the application again.',409);
          return {hosts:trivy.applicationHosts(all,app)};
        }
        if (id && parameters.get('full')==='1') return {report:trivy.detail(id,true)};
        const next=new Map();
        for (const plan of query("SELECT * FROM schedule_plan WHERE action='trivy' AND deleted=0 AND cancelled=0 AND next_due IS NOT NULL ORDER BY next_due").all()) {
          for (const target of planTargets(plan)) if (!next.has(target.id)) next.set(target.id,plan);
        }
        for (const host of all) {
          const plan=next.get(host.id);
          host.next=plan?.next_due ?? host.next;
          host.nextPlan=plan?.id;
        }
        return {hosts:all, report:id ? trivy.detail(id) : null, serverTime:now};
      }
      if (method==='POST') {
        const host=all.find(item=>item.id===body.host);
        requireValue(host,'Host not found.',404);
        requireValue(['scan','retry','cancel'].includes(body.action),'Use Scheduling to manage recurring scans.');
        if (body.action==='scan') requireValue(host.available,'This host needs a registered agent that supports central scanning.');
        return trivy.configure(host.id,body,now);
      }
    }
    if (path === '/api/schedule/overview' && method === 'GET') return inventory.dashboard();
    if (path === '/api/schedule/inventory/rescan' && method === 'POST') {
      const hostId=text(body.host,80), host=hosts().find(item=>item.id===hostId);
      const channels=Array.isArray(body.channels)?[...new Set(body.channels)]:[body.channel];
      requireValue(host && !removing(hostId), 'This host is unavailable.');
      requireValue(channels.length>0 && channels.every(channel=>patchChannels.includes(channel)), 'Select one or more valid agent channels.');
      const allowed=host.os==='Linux'?['linux']:host.os==='Windows'?windows:[];
      requireValue(channels.every(channel=>allowed.includes(channel)), 'Select channels that match this host operating system.');
      return transaction(()=>{
        const registered=new Set(query(registeredRunners).all().filter(row=>row.host===hostId).map(row=>row.channel));
        requireValue(channels.every(channel=>registered.has(channel)), 'A selected channel has no registered agent.');
        const requeued=[];
        for (const channel of channels) {
          const current=query('SELECT scan_requested,scan_attempt FROM runner_inventory WHERE host=? AND channel=?').get(hostId,channel);
          if (current?.scan_requested!=null || current?.scan_attempt) requeued.push(channel);
          queueInventory(hostId,channel,now);
        }
        return {queued:true,channels,requeued};
      });
    }
    if (path === '/api/schedule/host-activity' && method === 'GET') {
      const host=parameters.get('host');
      if (!hosts().some(item=>item.id===host)) throw new InputError('Host not found.',404);
      const latest=predicate=>{
        const row=query(`SELECT r.name,r.action,q.channel,q.state,q.started,q.finished,q.report
          FROM schedule_result q JOIN schedule_run r ON r.id=q.run_id
          WHERE q.host=? AND q.started IS NOT NULL AND q.report IS NOT NULL AND ${predicate}
          ORDER BY q.started DESC,q.finished DESC,r.id DESC LIMIT 1`).get(host);
        return row ? {...row,report:JSON.parse(row.report)} : null;
      };
      return {
        installation:latest("r.action IN ('linux','windows-update','winget')"),
        reboot:latest("r.action='reboot'"),
        events:query('SELECT channel,recorded,kind,message FROM host_agent_event WHERE host=? ORDER BY id DESC LIMIT 50').all(host),
        scans:inventory.detail(host).snapshots.map(({channel,scanError,scanErrorAt})=>({channel,scanError,scanErrorAt}))
      };
    }
    if (path === '/api/schedule/inventory' && method === 'GET') {
      const key = parameters.get('host');
      if (!key) return inventory.list();
      const entry = inventory.detail(key);
      if (!entry) throw new InputError('Host not found.',404);
      const summary=inventory.hostSummary(key).filter(s=>s.active);
      const channels=listRunners().filter(r=>r.host===key).map(r=>{
        const scan=summary.find(s=>s.channel===r.channel);
        const snapshot=entry.snapshots.find(s=>s.channel===r.channel);
        return {id:r.channel,offers:scan?.total ?? 0,current:completeInventory(scan,now),
          lastScan:snapshot?.received ?? null,scanRequested:snapshot?.scanRequested ?? null,scanStartedAt:snapshot?.scanStartedAt ?? null,scanOfferedAt:snapshot?.scanOfferedAt ?? null,
          scanError:snapshot?.scanError ?? null,scanErrorAt:snapshot?.scanErrorAt ?? null,lastContact:r.last_seen};
      });
      return {...entry,channels,rebootRequired:rebootRequiredHosts().includes(key)};
    }
    if (path === '/api/schedule/agents' && method === 'GET') {
      const runners = listRunners();
      const registrations = new Map(runners.filter(runner=>runner.channel==='linux').map(runner=>[runner.host,runner.last_seen]));
      const excluded = new Set(query('SELECT host FROM host_removal').all().map(row=>row.host));
      const scanners = new Map(trivy.list(hosts(),registrations,excluded,now).map(row=>[row.id,row]));
      return {agentsAutoUpdate:autoUpdate,agentRelease,runners:runners.map(row=>{
        const scan=row.channel==='linux' ? scanners.get(row.host) : null;
        return {...row,update_available:newerRelease(row.agent_version),migration_available:goMigrationAvailable(row),
          ...(scan ? {trivyStatus:scan?.running?'Scanning':scan?.queued?'Queued':({completed:'Completed',partial:'Partial results',unsupported:'Coverage unverified',failed:'Failed'})[scan?.status] || 'Not scanned',
          trivyAvailable:scan.available, trivyCapabilityStatus:scan.capabilityStatus, trivySeen:scan.lastSeen} : {})};
      })};
    }
    if (path === '/api/schedule/agent-update' && method === 'POST') {
      if (body.all===true) return transaction(()=>{
        const eligibleHosts=new Map(hosts().map(host=>[host.id,host.os]));
        const removals=new Set(query('SELECT host FROM host_removal').all().map(row=>row.host));
        const queue=query('UPDATE schedule_runner SET update_requested=? WHERE host=? AND channel=? AND update_requested IS NULL');
        let queued=0;
        for (const runner of listRunners()) {
          const os=eligibleHosts.get(runner.host);
          const valid=os==='Linux' ? runner.channel==='linux' : os==='Windows' && windows.includes(runner.channel);
          if (valid && !removals.has(runner.host) && (newerRelease(runner.agent_version)||goMigrationAvailable(runner))) {
            queued+=Number(queue.run(now,runner.host,runner.channel).changes);
          }
        }
        return {queued};
      });
      const row = listRunners().find(item=>item.host===body.host && item.channel===body.channel);
      requireValue(row && !removing(row.host) && (newerRelease(row.agent_version)||goMigrationAvailable(row)), 'This agent has no supported update available.');
      query('UPDATE schedule_runner SET update_requested=? WHERE host=? AND channel=?').run(now,row.host,row.channel);
      return {queued:true};
    }
    if (path === '/api/schedule' && method === 'GET') { tick(now); return list(); }
    if (path === '/api/schedule/install-all' && method === 'POST') {
      if (Array.isArray(body.channels)) return transaction(()=>{
        const channels=[...new Set(body.channels)].sort(), fingerprint=JSON.stringify([body.host,channels]);
        requireValue(body.confirmed===true && channels.length && channels.every(c=>patchChannels.includes(c)) && /^[a-zA-Z0-9-]{16,80}$/.test(body.requestId),'Confirm the update channels.');
        const prior=query('SELECT * FROM install_request WHERE id=?').get(body.requestId);
        if (prior) { requireValue(prior.fingerprint===fingerprint,'Request changed.'); return JSON.parse(prior.result); }
        const host=hosts().find(h=>h.id===body.host);
        requireValue(host && !removing(host.id),'Host unavailable.');
        const scans=inventory.hostSummary(host.id);
        const ids=channels.map(channel=>{
          requireValue(scans.some(s=>s.host===host.id && s.channel===channel && s.total>0 && completeInventory(s,now)),'An update channel changed. Reload the host inventory.');
          return addPlan({name:('Install updates · '+host.name+' · '+channel).slice(0,160),action:channel,wall:wallTime(now),repeat:'once',window:60,parallel:1,scope:'selected',targets:[host.id],packages:'',all:true},now,true).id;
        });
        query('INSERT INTO install_request VALUES(?,?,?)').run(body.requestId,fingerprint,JSON.stringify({ids}));
        return {ids};
      });
      requireValue(['linux','windows-update','winget'].includes(body.channel) && body.confirmed === true,
        'Confirm installation for a valid update channel.');
      const host = hosts().find(item=>item.id===body.host);
      requireValue(host && query('SELECT 1 FROM ('+registeredRunners+') r WHERE r.host=? AND r.channel=?')
        .get(body.host,body.channel), 'A registered agent is required for this host and channel.');
      return addPlan({name:('Install all updates · '+host.name).slice(0,160),action:body.channel,
        wall:wallTime(now),repeat:'once',window:60,parallel:1,scope:'selected',targets:[host.id],packages:'',all:true},now,true);
    }
    if (path === '/api/schedule/plans' && method === 'POST') return addPlan(body,now);
    if (path === '/api/schedule/plan' && method === 'GET') {
      tick(now);
      const plan = existingPlan(parameters.get('id'));
      return {...plan, packages:JSON.parse(plan.packages), targets:planTargets(plan), pilots:JSON.parse(plan.pilots), membership:JSON.parse(plan.membership), nextWall:plan.next_due === null ? '' : wallTime(plan.next_due)};
    }
    if (path === '/api/schedule/edit' && method === 'POST') return editPlan(body,now);
    if (path === '/api/schedule/cancel' && method === 'POST') return endPlan(body,now,false);
    if (path === '/api/schedule/clear-completed' && method === 'POST') {
      const result=query(`UPDATE schedule_plan AS p SET deleted=1,revision=revision+1
        WHERE p.deleted=0 AND p.cancelled=0 AND p.repeat='once' AND p.next_due IS NULL
          AND EXISTS (SELECT 1 FROM schedule_run r WHERE r.plan_id=p.id)
          AND NOT EXISTS (SELECT 1 FROM schedule_run r JOIN schedule_result q ON q.run_id=r.id
            WHERE r.plan_id=p.id AND q.state IN ('waiting','running','unknown'))
          AND NOT EXISTS (SELECT 1 FROM schedule_run r JOIN pilot_gate g ON g.run_id=r.id
            WHERE r.plan_id=p.id AND g.state IN ('pending','paused'))`).run();
      return {removed:result.changes};
    }
    if (path === '/api/schedule/delete' && method === 'POST') return endPlan(body,now,true);
    if (path === '/api/schedule/release' && method === 'POST') {
      requireValue(body.confirmed === true && ['running','unknown'].includes(body.state),
        'Confirm that no maintenance is running or pending a restart on the host.');
      if (body.state==='unknown') {
        const job=query('SELECT channel,finished FROM schedule_result WHERE run_id=? AND host=? AND state=?')
          .get(text(body.id,80),text(body.host,80),body.state);
        const scan=job && query(`SELECT received AS inventory_received,update_state AS inventory_state,
          scan_requested AS inventory_scan_requested,scan_started_at AS inventory_scan_started_at,scan_offered_at AS inventory_scan_offered_at,
          scan_error_at AS inventory_scan_error_at,json_extract(payload,'$.truncated') AS inventory_truncated
          FROM runner_inventory WHERE host=? AND channel=?`).get(text(body.host,80),job.channel);
        requireValue(scan && verificationState({...scan,finished:job.finished},now)==='fresh',
          'A fresh, complete inventory is required before releasing this host. Queue an inventory scan and review its results.');
      }
      const changed = query(`UPDATE schedule_result SET state='action',finished=?,
        report=json_set(COALESCE(report,'{}'),'$.operatorNote',?),reservation=NULL,reservation_expires=NULL
        WHERE run_id=? AND host=? AND state=?`)
        .run(now,'The operator released the host after manual verification.',
          text(body.id,80),text(body.host,80),body.state).changes;
      if (!changed) throw new InputError('The host status changed. Refresh the run results before releasing it.',409);
      return {ok:true};
    }
    if (path === '/api/schedule/targets' && method === 'GET') {
      const row = existingPlan(parameters.get('id'));
      return {name:row.name, targets:planTargets(row)};
    }
    if (path === '/api/schedule/result' && method === 'GET') {
      const requestedPage = Math.max(0,Number.parseInt(parameters.get('page'),10) || 0);
      const key = text(parameters.get('id'),80);
      const group = parameters.get('state') || 'all';
      const states = {
        all:'1', issues:"q.state IN ('failed','action','unknown','missed')",
        waiting:"q.state='waiting'", running:"q.state='running'",
        successful:"q.state IN ('installed','verified','noop','scanned')", cancelled:"q.state='cancelled'"
      };
      requireValue(Object.hasOwn(states,group),'Select a valid result filter.');
      const search = text(parameters.get('q'),200);
      const where = `q.run_id=? AND ${states[group]} AND instr(lower(q.hostname),lower(?))>0`;
      const total = query('SELECT count(*) AS total FROM schedule_result q WHERE '+where).get(key,search).total;
      const page = Math.min(requestedPage,Math.max(0,Math.ceil(total/50)-1));
      const run=query('SELECT name FROM schedule_run WHERE id=?').get(key);
      const rows = query(`SELECT q.run_id,q.host,q.hostname,q.channel,q.state,q.started,q.finished,q.report,
          (SELECT action FROM schedule_run WHERE id=q.run_id) AS action,
          i.received AS inventory_received,i.update_state AS inventory_state,i.total AS inventory_total,
          i.scan_requested AS inventory_scan_requested,
          i.scan_started_at AS inventory_scan_started_at,i.scan_offered_at AS inventory_scan_offered_at,
          i.scan_error AS inventory_scan_error,i.scan_error_at AS inventory_scan_error_at,
          json_extract(i.payload,'$.truncated') AS inventory_truncated,
          EXISTS(SELECT 1 FROM schedule_runner a WHERE a.host=q.host AND a.channel=q.channel) AS can_rescan,
          b.run_id AS blocking_id,
          blocked.name AS blocking_name,b.state AS blocking_state
        FROM schedule_result q
        LEFT JOIN runner_inventory i ON i.host=q.host AND i.channel=q.channel
        LEFT JOIN schedule_result b ON b.host=q.host AND q.state='waiting' AND b.run_id=(
          SELECT active.run_id FROM schedule_result active
          WHERE active.host=q.host AND active.state IN ('running','unknown')
          ORDER BY active.started,active.run_id LIMIT 1
        )
        LEFT JOIN schedule_run blocked ON blocked.id=b.run_id
        WHERE ${where} ORDER BY q.hostname,q.host LIMIT 50 OFFSET ?`).all(key,search,page*50)
        .map(row=>({...row,report:row.report?JSON.parse(row.report):null,
          verification:row.state==='unknown'?verificationState(row,now):undefined,
          canRescan:row.can_rescan===1}));
      return {total,page,name:run?.name,rows};
    }
    if (path === '/api/schedule/runner' && method === 'POST') {
      const host = hosts().find(h=>h.id===body.host);
      requireValue(host && (host.os==='Linux' ? body.channel==='linux' : windows.includes(body.channel)), 'Select an agent channel that matches the host operating system.');
      requireValue(!removing(host.id), 'Keep this agent credential active until removal finishes.');
      if (body.revoke === true) {
        transaction(()=>{
          for (const table of ['schedule_runner','agent_identity','agent_enrollment']) {
            query('DELETE FROM '+table+' WHERE host=? AND channel=?').run(host.id,body.channel);
          }
        });
        return {ok:true};
      }
      const token = randomBytes(32).toString('hex');
      if (enterprise) {
        const fingerprint=typeof body.fingerprint==='string'?body.fingerprint.replace(/[:\s]/g,'').toLowerCase():'';
        requireValue(/^[a-f0-9]{64}$/.test(fingerprint),'Enter the device certificate SHA-256 fingerprint.');
        const reused=query(`SELECT 1 FROM agent_identity WHERE fingerprint=? AND host<>?
          UNION ALL SELECT 1 FROM agent_enrollment WHERE fingerprint=? AND host<>? AND expires>? LIMIT 1`)
          .get(fingerprint,host.id,fingerprint,host.id,now);
        requireValue(!reused,'This certificate is already assigned to another host.');
        const expires=now+15*minute;
        query(`INSERT INTO agent_enrollment (host,channel,token_hash,fingerprint,expires) VALUES (?,?,?,?,?)
          ON CONFLICT(host,channel) DO UPDATE SET token_hash=excluded.token_hash,fingerprint=excluded.fingerprint,expires=excluded.expires`)
          .run(host.id,body.channel,digest(token),fingerprint,expires);
        return {token:'enroll-'+token,expires};
      }
      transaction(()=>{
        query('DELETE FROM agent_identity WHERE host=? AND channel=?').run(host.id,body.channel);
        const runtime=body.channel==='linux'?'python':'powershell';
        query(`INSERT INTO schedule_runner (host,channel,token_hash,agent_runtime) VALUES (?,?,?,?)
          ON CONFLICT(host,channel) DO UPDATE SET token_hash=excluded.token_hash,last_seen=NULL,agent_version=NULL,update_requested=NULL,agent_runtime=excluded.agent_runtime`).run(host.id,body.channel,digest(token),runtime);
      });
      return {token};
    }
    throw new InputError('Page not found.',404);
  }
  return { api, tick, downloadHost, runtimeHost, nextTrivy:platform=>trivy.nextInput(clock(),platform),
    saveTrivy:(host,id,report)=>transaction(()=>{
      const now=clock();
      const saved=trivy.save(host,{id,report},now);
      const state=report.status==='completed' && report.total===report.findings.length?'scanned':
        report.status==='partial' || report.status==='completed'?'action':'failed';
      query(`UPDATE schedule_result SET state=?,finished=?,reservation=NULL,report=?
        WHERE host=? AND channel='trivy' AND state='running' AND reservation=?`)
        .run(state,now,JSON.stringify({message:['Trivy '+report.status,
          ['scanned','action'].includes(state)?report.total+' reported findings':'',report.reason].filter(Boolean).join(' · ')}),host,id);
      return saved;
    }), reportInventory:channel=>inventory.dashboard({report:true,channel}) };
}
