import { gzipSync } from 'node:zlib';
import { rootCertificates } from 'node:tls';
import { mkdtempSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { makeSbom, scanPackageEvidence } from '../trivy-central.mjs';
import assert from 'node:assert/strict';
import { runInNewContext } from 'node:vm';
import { readFileSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { test } from 'node:test';
import { scheduler, wallTime } from '../schedule.mjs';
import { homeLogin } from '../home-login.mjs';
import { agentBootstrap, agentBundle, agentRuntime, downloadProxyContext, matchesHostAddress } from '../agent-download.mjs';

const minute=60_000;
function setup(t,{existing=false,enterprise=false,agentRelease,autoUpdate=false,centralTrivy=false,goRuntimeBundle}={}) {
  const db=new DatabaseSync(':memory:');
  t.after(()=>db.close());
  const migrate=file=>db.exec(readFileSync(new URL('../drizzle/'+file,import.meta.url),'utf8'));
  migrate('0000_workspace.sql');
  if (existing) {
    migrate('0001_scheduler.sql');
    migrate('0003_schedule_management.sql');
  }
  let now=Date.parse('2026-12-01T10:00:00Z');
  const advance=amount=>{now+=amount;};
  const hosts=['one','two'].map(id=>({id,name:id,os:'Windows',site:'QA',group:'QA',env:'Test'}));
  db.prepare('INSERT INTO rollout_workspace (id,revision,payload) VALUES (1,1,?)').run(JSON.stringify({hosts}));
  const schedule=scheduler(db,()=>now,{enterprise,agentRelease,autoUpdate,centralTrivy,runtimeBundle:agentRuntime,goRuntimeBundle});
  const api=(path,body,token,params)=>schedule.api('/api/'+path,body?'POST':'GET',body??{},
    token?'Bearer '+token:undefined,new URLSearchParams(params));
  const register=(host,channel)=>api('schedule/runner',{host,channel}).token;
  const poll=(token,options={reserveJob:true})=>api('runner/poll',options,token).job;
  const claim=(token,job)=>api('runner/poll',{claim:{id:job.id,reservation:job.reservation}},token).accepted;
  const inventory=(token,snapshot={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]})=>api('runner/poll',{inventory:snapshot},token);
  const plan=(action,targets=['one'],window=60)=>api('schedule/plans',{name:action,action,targets,window,parallel:1,
    wall:wallTime(now+minute),repeat:'once',scope:'selected',all:true,confirmReboot:true}).id;
  const results=id=>api('schedule/result',null,null,{id}).rows;
  return {advance,api,claim,db,inventory,plan,poll,register,results,schedule,time:()=>now};
}
test('an unacknowledged offer expires and a late acknowledgement is rejected',t=>{
  const f=setup(t,{existing:true}), token=f.register('one','windows-update');
  f.plan('reboot');
  f.advance(minute);
  const first=f.poll(token);
  assert.match(first.reservation,/^[a-f0-9]{32}$/);
  assert.equal(f.results(first.id)[0].state,'waiting');
  assert.equal(f.poll(token),null);
  f.advance(2*minute);
  assert.equal(f.claim(token,first),false);
  const second=f.poll(token);
  assert.equal(second.id,first.id);
  assert.notEqual(second.reservation,first.reservation);
  assert.equal(f.claim(token,first),false);
  assert.equal(f.claim(token,second),true);
  assert.equal(f.claim(token,second),true);
  assert.equal(f.results(second.id)[0].state,'running');
  assert.ok(!('reservation' in f.results(second.id)[0]));
});

test('reservations respect host, channel and parallel limits',t=>{
  const f=setup(t);
  const one=f.register('one','windows-update'), two=f.register('two','windows-update'), winget=f.register('one','winget');
  f.inventory(one); f.inventory(two); f.inventory(winget);
  f.plan('reboot',['one','two']);
  f.plan('winget');
  f.advance(minute);
  const job=f.poll(one);
  assert.equal(f.claim(two,job),false);
  assert.equal(f.claim(winget,job),false);
  assert.equal(f.poll(two),null);
  assert.equal(f.poll(winget),null);
  assert.equal(f.claim(one,job),true);
  f.api('runner/report',{id:job.id,state:'verified',message:'Restart verified'},one);
  assert.equal(f.poll(two).id,job.id);
  assert.equal(f.poll(winget).action,'winget');
});

test('expired start windows and cancelled offers cannot start',t=>{
  const f=setup(t), token=f.register('one','windows-update');
  f.inventory(token);
  const planId=f.plan('reboot',['one'],5);
  f.advance(5*minute);
  const job=f.poll(token);
  assert.ok(job);
  f.advance(minute);
  assert.equal(f.claim(token,job),false);
  assert.equal(f.results(job.id)[0].state,'missed');
  const another=f.plan('windows-update');
  assert.notEqual(another,planId);
  f.advance(minute);
  const pending=f.poll(token);
  f.api('schedule/cancel',{id:another});
  assert.equal(f.claim(token,pending),false);
  assert.equal(f.results(pending.id)[0].state,'cancelled');
});

test('a started legacy job keeps blocking and can be released only after verification',t=>{
  const f=setup(t), token=f.register('one','windows-update'), winget=f.register('one','winget');
  f.inventory(token); f.inventory(winget);
  f.plan('windows-update');
  f.advance(minute);
  const legacy=f.poll(token,{});
  assert.equal(legacy.reservation,undefined);
  assert.equal(f.results(legacy.id)[0].state,'running');
  const planId=f.plan('winget');
  f.advance(minute);
  assert.equal(f.poll(winget),null);
  const listed=f.api('schedule');
  const next=listed.runs.find(run=>run.plan_id===planId);
  assert.equal(f.results(next.id)[0].blocking_id,legacy.id);
  assert.equal(f.results(next.id)[0].blocking_state,'running');
  assert.throws(()=>f.api('schedule/release',{id:legacy.id,host:'one',state:'running'}),/Confirm/);
  assert.throws(()=>f.api('schedule/release',{id:legacy.id,host:'one',state:'unknown',confirmed:true}),/fresh, complete inventory/);
  f.api('runner/report',{id:legacy.id,state:'unknown',message:'Agent interrupted'},token);
  assert.equal(f.results(next.id)[0].blocking_state,'unknown');
  assert.equal(f.poll(winget),null);
  f.advance(minute);
  f.api('runner/poll',{inventory:{system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]}},token);
  f.api('schedule/release',{id:legacy.id,host:'one',state:'unknown',confirmed:true});
  assert.equal(f.results(legacy.id)[0].state,'action');
  assert.equal(f.poll(winget).id,next.id);
});

test('acknowledged work remains blocked even when a result goes missing',t=>{
  const f=setup(t), token=f.register('one','windows-update');
  f.plan('reboot');
  f.advance(minute);
  const job=f.poll(token);
  assert.equal(f.claim(token,job),true);
  f.advance(13*60*minute);
  f.plan('windows-update');
  f.advance(minute);
  assert.equal(f.poll(token),null);
  assert.equal(f.results(job.id)[0].state,'unknown');
  assert.equal(f.claim(token,job),false);
});

test('host removal waits for both Windows channels and cancels pending patch work',t=>{
  const f=setup(t), windows=f.register('one','windows-update'), winget=f.register('one','winget');
  const plan=f.plan('reboot');
  f.advance(minute);
  const oldOffer=f.poll(windows);
  const request=f.api('schedule/host-removal',{host:'one',confirmed:true});
  assert.equal(request.finished,null);
  assert.equal(f.claim(windows,oldOffer),false);
  assert.equal(f.results(oldOffer.id)[0].state,'cancelled');
  assert.throws(()=>f.plan('reboot'),/being removed/);
  assert.equal(f.poll(windows,{}),null);
  const status=()=>f.api('schedule/host-removal').removals;
  assert.equal(status().find(x=>x.channel==='windows-update').state,'upgrade');
  const check=(token,options)=>f.api('runner/poll',options,token);
  assert.equal(check(windows,{supportsRemoval:true}).removal.id,request.id);
  assert.throws(()=>check(winget,{removalResult:{id:request.id,ok:true}}),/matching/);
  check(windows,{removalResult:{id:request.id,ok:true}});
  assert.equal(status().find(x=>x.channel==='windows-update').state,'done');
  assert.ok(f.api('schedule').inventory.some(x=>x.id==='one'));
  assert.equal(check(winget,{supportsRemoval:true}).removal.id,request.id);
  check(winget,{removalResult:{id:request.id,ok:false,detail:'Permission error'}});
  assert.equal(status().find(x=>x.channel==='winget').detail,'Permission error');
  check(winget,{removalResult:{id:request.id,ok:true}});
  assert.deepEqual(status(),[]);
  assert.ok(!f.api('schedule').inventory.some(x=>x.id==='one'));
  assert.throws(()=>check(windows,{supportsRemoval:true}),/credentials/);
  assert.deepEqual(f.api('schedule/targets',null,null,{id:plan}).targets,[]);
  assert.equal(f.results(oldOffer.id)[0].state,'cancelled');
});

test('host removal is blocked by active maintenance and removes empty registrations immediately',t=>{
  const f=setup(t), windows=f.register('one','windows-update');
  f.plan('reboot');
  f.advance(minute);
  const job=f.poll(windows);
  assert.equal(f.claim(windows,job),true);
  assert.throws(()=>f.api('schedule/host-removal',{host:'one',confirmed:true}),/running or unconfirmed/);
  assert.throws(()=>f.api('schedule/host-removal',{host:'two'}),/confirm/);
  assert.ok(f.api('schedule/host-removal',{host:'two',confirmed:true}).finished);
  assert.deepEqual(f.api('schedule').inventory.map(host=>host.id),['one']);
});

test('an administrator can recover a dispatched removal per channel after verifying local cleanup',t=>{
  const f=setup(t), windows=f.register('one','windows-update'), winget=f.register('one','winget');
  const route='schedule/host-removal';
  const remove=f.api(route,{host:'one',confirmed:true});
  const confirm=(channel,confirmed=true)=>f.api(route,{host:'one',action:'confirm-local-removal',channel,confirmed});
  assert.throws(()=>confirm('windows-update'),/dispatched/);
  const poll=(token,options)=>f.api('runner/poll',options,token);
  assert.equal(poll(windows,{supportsRemoval:true}).removal.id,remove.id);
  poll(windows,{removalResult:{id:remove.id,ok:false,detail:'Directory is in use'}});
  assert.throws(()=>confirm('windows-update',false),/confirm/);
  assert.equal(confirm('windows-update').finished,null);
  assert.equal(f.api(route).removals.find(row=>row.channel==='windows-update').state,'done');
  assert.equal(f.api(route).removals.find(row=>row.channel==='winget').state,'waiting');
  assert.equal(poll(winget,{supportsRemoval:true}).removal.id,remove.id);
  assert.ok(confirm('winget').finished);
  assert.ok(confirm('winget').finished);
  assert.deepEqual(f.api(route).removals,[]);
  assert.throws(()=>poll(windows,{supportsRemoval:true}),/credentials/);
});

test('force removal unlocks an offline renamed host and preserves other targets and run history',t=>{
  const f=setup(t);
  const win=f.register('one','windows-update'), winget=f.register('one','winget'), other=f.register('two','windows-update');
  f.inventory(win); f.inventory(winget); f.inventory(other);
  const route='schedule/host-removal';
  const plan=f.plan('windows-update',['one','two']);
  f.advance(minute);
  const offer=f.poll(win);
  assert.ok(offer);
  const editWorkspace = update => {
    const row=f.db.prepare('SELECT revision,payload FROM rollout_workspace WHERE id=1').get();
    const workspace=JSON.parse(row.payload);
    update(workspace);
    f.db.prepare('UPDATE rollout_workspace SET revision=?,payload=? WHERE id=1').run(row.revision+1,JSON.stringify(workspace));
    return workspace;
  };
  editWorkspace(workspace=>{workspace.hosts[0].name='192.0.2.41';});
  const force=(removalId,confirmed=true)=>f.api(route,{action:'force-removal',host:'one',removalId,confirmed});
  assert.throws(()=>force('missing'),/pending removal/);
  const removal=f.api(route,{host:'one',confirmed:true});
  assert.ok(f.api(route).removals.every(row=>row.state==='waiting'));
  assert.throws(()=>force('wrong-id'),/pending removal/);
  assert.throws(()=>force(removal.id,false),/pending removal/);
  const finished=force(removal.id).finished;
  assert.ok(finished);
  assert.equal(force(removal.id).finished,finished);
  assert.deepEqual(f.api(route).removals,[]);
  assert.deepEqual(f.api('schedule/targets',null,null,{id:plan}).targets.map(row=>row.id),['two']);
  assert.equal(f.results(offer.id).find(row=>row.host==='one').state,'cancelled');
  assert.equal(f.poll(other).id,offer.id);
  for (const token of [win,winget]) assert.throws(()=>f.poll(token),/credentials/);
  assert.equal(f.db.prepare("SELECT count(*) AS total FROM host_removal_channel WHERE removal_id=? AND state='abandoned'").get(removal.id).total,2);
  const workspace=editWorkspace(data=>data.hosts.push({id:'readded',name:'192.0.2.41',os:'Windows',site:'QA',group:'QA',env:'Test'}));
  assert.equal(workspace.history[0].title,'Host force-removed');
  assert.equal(workspace.history[0].detail,'192.0.2.41');
  const replacement=f.register('readded','windows-update');
  assert.equal(f.poll(replacement),null);
  assert.throws(()=>f.poll(win),/credentials/);
});

test('restart warnings clear on verified reboot or newer boot evidence, not on incomplete inventory',t=>{
  const f=setup(t);
  const one=f.register('one','windows-update'), two=f.register('two','windows-update');
  f.inventory(one); f.inventory(two);
  const required=()=>f.api('schedule/reboot-required').hostIds;
  const report=(token,state,reboot=false)=>{
    const job=f.poll(token);
    assert.ok(job);
    assert.equal(f.claim(token,job),true);
    f.api('runner/report',{id:job.id,state,message:'Test report',reboot},token);
  };
  const inventory=(token,boot)=>f.poll(token,{
    inventory:{system:{boot},updateState:'ok',repoState:'ok',updates:[],repos:[]},
  });

  f.plan('windows-update',['one','two']);
  f.advance(minute);
  report(one,'installed',true);
  report(two,'failed',true);
  assert.deepEqual(required(),['one','two']);

  f.advance(minute);
  inventory(two,f.time()-2*minute);
  assert.deepEqual(required(),['one','two']);
  inventory(two,f.time()+minute);
  assert.deepEqual(required(),['one','two']);

  f.plan('reboot',['one']);
  f.advance(minute);
  report(one,'verified');
  assert.deepEqual(required(),['two']);

  inventory(two,f.time()-1);
  assert.deepEqual(required(),[]);
  f.advance(minute);
  inventory(two,undefined);
  assert.deepEqual(required(),[]);

  f.plan('windows-update',['two']);
  f.advance(minute);
  report(two,'installed',true);
  assert.deepEqual(required(),['two']);
});

test('automatic rollout status follows agent contact, patch inventory, jobs and reboot evidence',t=>{
  const f=setup(t);
  const info=()=>f.api('schedule/rollout').statuses.find(row=>row.host==='one');
  const inventory=(token,{state='ok',total=0,boot=undefined}={})=>f.poll(token,{
    inventory:{system:{boot},updateState:state,repoState:'ok',updates:total?[{id:'KB123456',candidate:'2'}]:[],repos:[],total},
  });
  assert.equal(info().state,'Planned');
  const windows=f.register('one','windows-update');
  assert.equal(info().state,'Awaiting first contact');
  f.poll(windows);
  assert.equal(info().state,'Awaiting inventory');
  inventory(windows,{state:'error'});
  assert.equal(info().state,'Action required');
  inventory(windows,{total:1});
  assert.equal(info().state,'Action required');
  inventory(windows);
  assert.equal(info().state,'Verified');
  assert.equal(info().verified,f.time());
  f.advance(minute);
  f.api('runner/poll',{inventoryFailure:'Temporary scan failure'},windows);
  const stale=f.api('schedule/inventory').coverage.one;
  assert.equal(stale.complete,false);
  assert.notEqual(stale.status,'clear');
  inventory(windows);


  const winget=f.register('one','winget');
  assert.equal(info().state,'Awaiting first contact');
  inventory(winget);
  assert.equal(info().state,'Verified');

  f.plan('windows-update');
  f.advance(minute);
  const offer=f.poll(windows);
  assert.equal(f.claim(windows,offer),true);
  assert.equal(info().state,'Maintenance in progress');
  f.api('runner/report',{id:offer.id,state:'failed',message:'Installation failed'},windows);
  assert.equal(info().state,'Failed');
  f.advance(minute);
  inventory(windows);
  assert.equal(info().state,'Verified');

  f.plan('windows-update');
  f.advance(minute);
  const next=f.poll(windows);
  assert.equal(f.claim(windows,next),true);
  f.api('runner/report',{id:next.id,state:'installed',message:'Installed an update',reboot:true},windows);
  assert.equal(info().state,'Restart required');
  assert.deepEqual(f.api('schedule/rollout').rebootRequired,['one']);
  f.advance(minute);
  inventory(windows,{boot:f.time()-1});
  assert.equal(info().state,'Verified');
  assert.equal(f.api('schedule/rollout').rebootRequired.length,0);

  f.advance(49*60*minute);
  assert.equal(info().state,'Action required');
  assert.match(info().reason,/stopped reporting/);
});

test('OS version comes from the newest usable inventory of the registered OS family',t=>{
  const f=setup(t);
  const version=()=>f.api('schedule/rollout').statuses.find(row=>row.host==='one').reportedOsVersion;
  const snapshot=(token,number)=>f.poll(token,{
    inventory:{system:{version:number},updateState:'ok',repoState:'ok',updates:[],repos:[]},
  });
  assert.equal(version(),'');
  const windows=f.register('one','windows-update');
  const winget=f.register('one','winget');
  snapshot(windows,'10.0.26100');
  f.advance(minute);
  snapshot(winget,'');
  assert.equal(version(),'10.0.26100');
  f.advance(minute);
  snapshot(winget,'10.0.26200');
  assert.equal(version(),'10.0.26200');

  const workspace=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace WHERE id=1').get().payload);
  workspace.hosts[0].os='Linux';
  f.db.prepare('UPDATE rollout_workspace SET payload=? WHERE id=1').run(JSON.stringify(workspace));
  assert.equal(version(),'');
  const linux=f.register('one','linux');
  f.advance(minute);
  snapshot(linux,'24.04');
  assert.equal(version(),'24.04');
});

test('a Home agent download is scoped to an active credential and channel',t=>{
  const f=setup(t), token=f.register('one','windows-update');
  assert.equal(f.schedule.downloadHost('Bearer '+token,'','windows-update').id,'one');
  assert.throws(()=>f.schedule.downloadHost('Bearer '+token,'','winget'),{status:401});
  f.api('schedule/runner',{host:'one',channel:'windows-update',revoke:true});
  assert.throws(()=>f.schedule.downloadHost('Bearer '+token,'','windows-update'),{status:401});
});

test('Enterprise download checks the certificate and leaves the code available for enrollment',t=>{
  const f=setup(t,{enterprise:true}), fingerprint='b'.repeat(64);
  const register=()=>f.api('schedule/runner',{host:'one',channel:'winget',fingerprint}).token;
  let auth='Bearer '+register();
  assert.throws(()=>f.schedule.downloadHost(auth,'c'.repeat(64),'winget'),{status:401});
  assert.equal(f.schedule.downloadHost(auth,fingerprint,'winget').id,'one');
  const enrolled=f.schedule.api('/api/runner/enroll','POST',{channel:'winget'},auth,new URLSearchParams(),fingerprint);
  assert.match(enrolled.token,/^[a-f0-9]{64}$/);
  assert.throws(()=>f.schedule.downloadHost(auth,fingerprint,'winget'),{status:401});
  auth='Bearer '+register();
  f.advance(16*minute);
  assert.throws(()=>f.schedule.downloadHost(auth,fingerprint,'winget'),{status:401});
});

test('Home uses the final client hop only from a trusted HTTPS proxy',async ()=>{
  const context=downloadProxyContext('172.21.0.1');
  assert.deepEqual(context('172.21.0.2','192.0.2.10','https'),{peer:'172.21.0.2',error:'proxy_not_trusted'});
  assert.equal(context('172.21.0.1','192.0.2.10','http').error,'proxy_https_header_invalid');
  assert.equal(context('172.21.0.1',undefined,'https').error,'proxy_client_ip_invalid');
  const {source}=context('::ffff:172.21.0.1','192.0.2.99, 192.0.2.10','https');
  assert.equal(source,'192.0.2.10');
  assert.equal(await matchesHostAddress('192.0.2.10',source),true);
  assert.equal(await matchesHostAddress('192.0.2.99',source),false);
  assert.equal(await matchesHostAddress('2001:0db8::1','2001:db8::1'),true);
  assert.equal(await matchesHostAddress('localhost','127.0.0.1'),true);
});

test('the prepared bootstrap carries the agent origin and Windows channel without credentials',()=>{
  const origin='https://agents.example.invalid';
  const windows=agentBootstrap('windows-update',origin).body;
  assert.ok(windows.includes("if (-not $Server) { $Server = [uri]'"+origin+"' }"));
  assert.ok(windows.includes("if (-not $Channel) { $Channel = 'windows-update' }"));
  assert.match(windows,/function Invoke-PatchplanRequest/);
  assert.doesNotMatch(windows,/# PATCHPLAN_TRANSPORT|# PATCHPLAN_DEFAULTS|enroll-[a-f0-9]{64}/);
  const winGet=agentBootstrap('winget',null).body;
  assert.ok(winGet.includes("if (-not $Channel) { $Channel = 'winget' }"));
  assert.doesNotMatch(winGet,/\$Server = \[uri\]'/);
  assert.ok(agentBootstrap('linux',origin).body.includes("default_server='"+origin+"'"));
  assert.ok(Object.hasOwn(agentBundle('windows-update','test').files,'Transport.ps1'));
});

test('Home console uses HTTPS except on loopback or in explicitly enabled HTTP tests',()=>{
  const secure = homeLogin({});
  assert.equal(secure.allowsOrigin('https://patchplan.example.com'),true);
  assert.equal(secure.allowsOrigin('http://127.0.0.1:8087'),true);
  assert.equal(secure.allowsOrigin('http://localhost:8087'),true);
  assert.equal(secure.allowsOrigin('http://[::1]:8087'),true);
  assert.equal(secure.allowsOrigin('http://patchplan.example.com'),false);
  assert.equal(homeLogin({PATCHPLAN_HOME_ALLOW_HTTP:'true'}).allowsOrigin('http://patchplan.example.com'),true);
});

test('scan requests stay isolated by channel and rejected or partial reports retry after an hour',t=>{
  const f=setup(t), token=f.register('one','windows-update'), other=f.register('one','winget');
  const snapshot={system:{},updateState:'partial',repoState:'partial',updates:[],repos:[]};
  const scan=(credential,body={})=>f.api('runner/poll',body,credential);
  scan(token,{inventory:snapshot});
  scan(other,{inventory:snapshot});
  const request=()=>f.api('schedule/inventory/rescan',{host:'one',channel:'windows-update'});
  request(); request();
  assert.equal(scan(other).inventoryDue,false);
  const rejected=scan(token,{inventory:{}});
  assert.equal(rejected.inventoryDue,false);
  assert.equal(rejected.inventoryFailureRecorded,true);
  const channel=f.api('schedule/inventory',null,null,{host:'one'}).channels.find(row=>row.id==='windows-update');
  assert.match(channel.scanError,/Inventory report rejected/);
  assert.equal(channel.scanRequested,null);
  request();
  assert.equal(scan(token,{inventory:snapshot}).inventoryDue,false);
  f.advance(59*minute);
  assert.equal(scan(token).inventoryDue,false);
  f.advance(minute);
  assert.equal(scan(token).inventoryDue,true);
  scan(token,{inventory:{...snapshot,updateState:'ok'}});
  f.advance(60*minute);
  assert.equal(scan(token).inventoryDue,false);
  assert.throws(()=>f.api('schedule/inventory/rescan',{host:'two',channel:'winget'}));
});

test('a rescan invalidates a waiting patch reservation and superseded scan results',t=>{
  const f=setup(t), token=f.register('one','windows-update');
  const snapshot={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]};
  const poll=body=>f.api('runner/poll',{inventoryAttemptProtocol:true,reserveJob:true,...body},token);
  const queue=()=>f.api('schedule/inventory/rescan',{host:'one',channel:'windows-update'});
  const channel=()=>f.api('schedule/inventory',null,null,{host:'one'}).channels[0];
  const initial=poll({}).inventoryAttempt;
  assert.ok(initial);
  assert.equal(channel().scanStartedAt,null);
  assert.equal(channel().scanOfferedAt,f.time());
  assert.equal(poll({inventoryStart:initial}).inventoryStartAccepted,true);
  assert.equal(poll({inventoryAttempt:initial,inventory:snapshot}).inventoryAccepted,true);
  f.plan('windows-update');
  f.advance(minute);
  const reservation=poll({}).job;
  assert.ok(reservation);
  queue();
  assert.equal(f.claim(token,reservation),false);
  const previous=poll({}).inventoryAttempt;
  assert.equal(poll({inventoryStart:previous}).inventoryStartAccepted,true);
  queue();
  const current=poll({}).inventoryAttempt;
  assert.notEqual(current,previous);
  assert.equal(poll({inventoryStart:previous}).inventoryStartAccepted,false);
  assert.equal(poll({inventoryAttempt:previous,inventory:snapshot}).inventorySuperseded,true);
  assert.equal(poll({inventoryAttempt:previous,inventoryFailure:'old failure'}).inventorySuperseded,true);
  assert.ok(channel().scanRequested);
  assert.equal(channel().scanError,null);
  assert.equal(poll({inventoryAttempt:current,inventory:snapshot}).inventoryAccepted,false);
  assert.equal(poll({inventoryStart:current}).inventoryStartAccepted,true);
  const latest=poll({inventoryAttempt:current,inventory:snapshot});
  assert.equal(latest.inventoryAccepted,true);
  assert.ok(latest.job);
  assert.equal(f.claim(token,latest.job),true);
  queue();
  assert.equal(f.claim(token,latest.job),true);
});

test('host inventory can queue package scans for multiple registered channels idempotently',t=>{
  const f=setup(t), windows=f.register('one','windows-update'), winget=f.register('one','winget');
  const snapshot={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]};
  const poll=(token,body={})=>f.api('runner/poll',body,token);
  poll(windows,{inventory:snapshot});
  poll(winget,{inventory:snapshot});
  const request=()=>f.api('schedule/inventory/rescan',{host:'one',channels:['windows-update','winget']});
  const first=request();
  assert.deepEqual(first.channels,['windows-update','winget']);
  assert.deepEqual(first.requeued,[]);
  assert.equal(poll(windows).inventoryDue,true);
  const duplicate=request();
  assert.deepEqual(duplicate.requeued,['windows-update','winget']);
  assert.equal(poll(winget).inventoryDue,true);
  assert.throws(()=>f.api('schedule/inventory/rescan',{host:'one',channels:['windows-update','linux']}));
});

test('a registered channel without inventory can queue its first scan and report failure',t=>{
  const f=setup(t), token=f.register('one','windows-update');
  const queued=f.api('schedule/inventory/rescan',{host:'one',channel:'windows-update'});
  assert.deepEqual(queued.requeued,[]);
  let detail=f.api('schedule/inventory',null,null,{host:'one'});
  assert.equal(detail.channels[0].scanRequested!=null,true);
  assert.equal(f.api('runner/poll',{},token).inventoryDue,true);
  const failed=f.api('runner/poll',{inventoryFailure:'Windows Update scan timed out'},token);
  assert.equal(failed.inventoryFailureRecorded,true);
  detail=f.api('schedule/inventory',null,null,{host:'one'});
  assert.equal(detail.channels[0].scanRequested,null);
  assert.match(detail.channels[0].scanError,/Windows Update scan timed out/);
  assert.equal(detail.snapshots[0].updateState,'error');
});

test('a queued inventory scan blocks patch dispatch, reports scan errors and retries without a stuck queue',t=>{
  const f=setup(t), token=f.register('one','windows-update');
  const snapshot={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]};
  f.inventory(token,snapshot);
  const previous=f.api('schedule/inventory',null,null,{host:'one'}).snapshots[0].received;
  f.plan('windows-update',['one'],180);
  f.advance(minute);
  const request=()=>f.api('schedule/inventory/rescan',{host:'one',channel:'windows-update'});
  assert.deepEqual(request().requeued,[]);
  assert.deepEqual(request().requeued,['windows-update']);
  const held=f.api('runner/poll',{reserveJob:true},token);
  assert.equal(held.inventoryDue,true);
  assert.equal(held.job,null,'a queued patch cannot bypass the requested fresh inventory');

  const failed=f.api('runner/poll',{inventoryFailure:'apt-get timed out'},token);
  assert.equal(failed.inventoryFailureRecorded,true);
  assert.equal(failed.job,null);
  let detail=f.api('schedule/inventory',null,null,{host:'one'});
  assert.equal(detail.channels[0].scanRequested,null,'a failed attempt is not left marked as queued');
  assert.match(detail.channels[0].scanError,/apt-get timed out/);
  assert.equal(detail.snapshots[0].received,previous,'a failed refresh does not relabel old package data as fresh');

  assert.equal(f.api('runner/poll',{reserveJob:true},token).job,null,'failed inventory keeps package work paused');
  f.advance(59*minute);
  assert.equal(f.api('runner/poll',{reserveJob:true},token).inventoryDue,false,'failed scans use a retry backoff');
  f.advance(minute);
  assert.equal(f.api('runner/poll',{reserveJob:true},token).inventoryDue,true,'the scan retries after the backoff');
  const recovered=f.api('runner/poll',{inventory:snapshot,reserveJob:true},token);
  assert.equal(recovered.inventoryAccepted,true);
  assert.ok(recovered.job?.reservation,'patch work resumes only after a complete fresh inventory');
  detail=f.api('schedule/inventory',null,null,{host:'one'});
  assert.equal(detail.channels[0].scanError,null);
});

test('a scan request that never returns inventory times out and becomes retryable',t=>{
  const f=setup(t), token=f.register('one','windows-update');
  f.inventory(token);
  f.api('schedule/inventory/rescan',{host:'one',channel:'windows-update'});
  const started=f.api('runner/poll',{reserveJob:true},token);
  assert.equal(started.inventoryDue,true);
  let detail=f.api('schedule/inventory',null,null,{host:'one'});
  assert.ok(detail.channels[0].scanStartedAt);
  f.advance(31*minute);
  f.api('runner/poll',{reserveJob:true},token);
  detail=f.api('schedule/inventory',null,null,{host:'one'});
  assert.equal(detail.channels[0].scanRequested,null);
  assert.equal(detail.channels[0].scanStartedAt,null);
  assert.match(detail.channels[0].scanError,/within 30 minutes/);
});

test('patch pages clamp out-of-range requests and stale offers cannot be queued',t=>{
  const f=setup(t), token=f.register('one','winget');
  const updates=Array.from({length:42},(_,i)=>({id:'Vendor.App'+i,candidate:'2'}));
  f.poll(token,{inventory:{system:{},updates,repos:[],updateState:'ok',repoState:'ok'}});
  const list=params=>f.api('schedule/patches',null,null,params);
  assert.equal(list({}).rows.length,40);
  assert.equal(list({page:'500'}).rows.length,2);
  assert.equal(list({q:'unmatched',page:'2'}).page,0);
  const target={channel:'winget',package:'Vendor.App1'};
  const eligible=()=>f.api('schedule/patches/hosts',null,null,target).hosts[0].selectable;
  assert.equal(eligible(),true);
  f.advance(721*minute);
  assert.equal(eligible(),false);
  assert.throws(()=>f.api('schedule/patches',{...target,requestId:crypto.randomUUID(),when:'now',parallel:1,
    selected:[{host:'one',version:'2'}]}),error=>error.status===409);
});

test('after downtime a recurring job can use today’s window exactly once',t=>{
  for (const [repeat,days] of [['daily',3],['weekly',14]]) {
    const f=setup(t), token=f.register('one','windows-update');
    f.api('schedule/plans',{name:'Restart',action:'reboot',targets:['one'],confirmReboot:true,
      window:60,parallel:1,wall:wallTime(f.time()+minute),repeat,scope:'selected'});
    f.advance((days*1440+30)*minute);
    const job=f.poll(token);
    assert.ok(job && f.claim(token,job));
    assert.deepEqual(f.api('schedule').runs.map(row=>[row.running,row.issues]),[[1,0],[0,1]]);
    assert.equal(f.poll(token),null);
  }
});

test('a report superseded by completed maintenance cannot schedule the package a second time',t=>{
  const f=setup(t), token=f.register('one','winget');
  const target={channel:'winget',package:'Vendor.App'};
  const snapshot={system:{},updateState:'ok',repoState:'ok',updates:[{id:target.package,candidate:'2'}],repos:[]};
  f.poll(token,{inventory:snapshot});
  f.plan('winget'); f.advance(minute);
  const job=f.poll(token);
  assert.ok(f.claim(token,job));
  f.api('runner/report',{id:job.id,state:'noop',message:'Already current'},token);
  assert.equal(f.api('schedule/patches/hosts',null,null,target).hosts[0].selectable,false);
  assert.throws(()=>f.api('schedule/patches',{...target,requestId:crypto.randomUUID(),when:'now',parallel:1,
    selected:[{host:'one',version:'2'}]}),error=>error.status===409);
  assert.equal(f.api('runner/poll',{},token).inventoryDue,true);
  f.advance(minute);
  f.poll(token,{inventory:{...snapshot,updates:[]}});
  assert.equal(f.api('schedule/patches/hosts',null,null,target).hosts.length,0);
});

test('a failed inventory without package data respects the retry interval',t=>{
  const f=setup(t), token=f.register('one','windows-update');
  const flags={wantInstalledPackages:true};
  const scan=f.api('runner/poll',{...flags,inventory:{system:{},updates:[],repos:[],updateState:'error',repoState:'error'}},token);
  assert.equal(scan.inventoryDue,false);
  f.advance(60*minute);
  assert.equal(f.api('runner/poll',flags,token).inventoryDue,true);
});

test('runtime updates require a newer release, an idle registered channel and HTTPS',t=>{
  for (const autoUpdate of [false,true]) {
    const f=setup(t,{agentRelease:'2.0.30',autoUpdate}), token=f.register('one','windows-update');
    const poll=(agentVersion,secure=true,checkAgentUpdate=false)=>f.schedule.api('/api/runner/poll','POST',
      {agentVersion,checkAgentUpdate,reserveJob:true},'Bearer '+token,new URLSearchParams(),'',secure);
    assert.equal(poll('2.0.29',false,true).update,null);
    assert.equal(poll('2.0.29').agentUpdateAvailable,autoUpdate?true:undefined);
    f.api('schedule/agent-update',{host:'one',channel:'windows-update'});
    const update=poll('2.0.29',true,true).update;
    assert.equal(update.channel,'windows-update');
    assert.deepEqual(Object.keys(update.files),['Runner.ps1']);
    const runtime=Buffer.from(update.files['Runner.ps1'],'base64').toString('utf8');
    assert.match(runtime,/function Get-PatchplanInventory/);
    assert.match(runtime,/function Invoke-PatchplanRequest/);
    f.plan('reboot'); f.advance(minute);
    const job=poll('2.0.29').job;
    assert.ok(f.claim(token,job));
    assert.equal(poll('2.0.29',true,true).update,null);
    assert.equal(poll('2.0.31',true,true).update,null);
    assert.equal(f.api('schedule/agents').runners[0].update_requested,null);
  }
});

test('Go runtime updates are versioned, architecture-specific and HTTPS-only',t=>{
  const manifest=(architecture,version)=>({version,channel:'linux',runtime:'go',architecture,sha256:'a'.repeat(64)});
  const f=setup(t,{agentRelease:'2.0.30',autoUpdate:false,goRuntimeBundle:manifest});
  f.db.prepare('UPDATE rollout_workspace SET payload=? WHERE id=1').run(JSON.stringify({hosts:[{id:'one',name:'one',os:'Linux',site:'QA',group:'QA',env:'Test'}]}));
  const token=f.register('one','linux');
  const poll=(secure,architecture='amd64')=>f.schedule.api('/api/runner/poll','POST',{
    agentRuntime:'go',agentVersion:'2.0.29',architecture,checkAgentUpdate:true
  },'Bearer '+token,new URLSearchParams(),'',secure);
  assert.equal(poll(true).update,null);
  assert.equal(f.api('schedule/agents').runners[0].update_available,true);
  assert.equal(f.api('schedule/agent-update',{host:'one',channel:'linux'}).queued,true);
  assert.equal(poll(false).update,null);
  assert.deepEqual(poll(true).update,manifest('amd64','2.0.30'));
  assert.throws(()=>poll(true,'mips64'),error=>error.status===400);
});

test('Python Linux agents receive a Go migration only when explicitly or automatically enabled and idle',t=>{
  const manifest={version:'2.0.87',channel:'linux',runtime:'go',architecture:'amd64',sha256:'b'.repeat(64),serviceFiles:{}};
  for (const autoUpdate of [false,true]) {
    const f=setup(t,{agentRelease:'2.0.87',autoUpdate,goRuntimeBundle:()=>manifest});
    const data=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
    data.hosts[0].os='Linux';
    f.db.prepare('UPDATE rollout_workspace SET payload=? WHERE id=1').run(JSON.stringify(data));
    const token=f.register('one','linux');
    const poll=body=>f.schedule.api('/api/runner/poll','POST',body,'Bearer '+token,new URLSearchParams(),'',true);
    const snapshot={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]};
    poll({agentRuntime:'python',agentVersion:'2.0.87',inventory:snapshot});
    const runner=f.api('schedule/agents').runners[0];
    assert.equal(runner.update_available,false);
    assert.equal(runner.migration_available,true);
    if (!autoUpdate) assert.deepEqual(f.api('schedule/agent-update',{host:'one',channel:'linux'}),{queued:true});
    const reply=poll({agentRuntime:'python',agentVersion:'2.0.87',agentMigrationBridge:true,
      architecture:'amd64',reserveJob:true});
    assert.deepEqual(reply.goMigration,manifest);
    assert.equal(f.api('schedule/agents').runners[0].update_requested!==null,!autoUpdate);
  }
});

test('Python-to-Go migration is deferred while maintenance work is offered',t=>{
  const manifest={version:'2.0.87',channel:'linux',runtime:'go',architecture:'amd64',sha256:'c'.repeat(64),serviceFiles:{}};
  const f=setup(t,{agentRelease:'2.0.87',autoUpdate:true,goRuntimeBundle:()=>manifest});
  const data=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
  data.hosts[0].os='Linux';
  f.db.prepare('UPDATE rollout_workspace SET payload=? WHERE id=1').run(JSON.stringify(data));
  const token=f.register('one','linux');
  const poll=body=>f.schedule.api('/api/runner/poll','POST',body,'Bearer '+token,new URLSearchParams(),'',true);
  poll({agentRuntime:'python',agentVersion:'2.0.87',inventory:{system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]}});
  f.plan('reboot',['one']); f.advance(minute);
  const reply=poll({agentRuntime:'python',agentVersion:'2.0.87',agentMigrationBridge:true,
    architecture:'amd64',reserveJob:true});
  assert.ok(reply.job);
  assert.equal(reply.goMigration,undefined);
});

test('2.0.84 Linux agents get the bridge update before Go migration is offered',t=>{
  const manifest={version:'2.0.87',channel:'linux',runtime:'go',architecture:'amd64',sha256:'d'.repeat(64),serviceFiles:{}};
  const f=setup(t,{agentRelease:'2.0.87',autoUpdate:true,goRuntimeBundle:()=>manifest});
  const data=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
  data.hosts[0].os='Linux';
  f.db.prepare('UPDATE rollout_workspace SET payload=? WHERE id=1').run(JSON.stringify(data));
  const token=f.register('one','linux');
  const poll=body=>f.schedule.api('/api/runner/poll','POST',body,'Bearer '+token,new URLSearchParams(),'',true);
  const update=poll({agentVersion:'2.0.81',checkAgentUpdate:true}).update;
  assert.equal(update.version,'2.0.87');
  const bridge=Buffer.from(update.files['patchplan-runner.py'],'base64').toString('utf8');
  assert.match(bridge,/agentMigrationBridge/);
  const reply=poll({agentRuntime:'python',agentVersion:'2.0.87',agentMigrationBridge:true,architecture:'amd64',
    inventory:{system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]}});
  assert.deepEqual(reply.goMigration,manifest);
});

test('interactive WinGet launcher forwards the runner arguments and waits without showing a window',()=>{
  const installer=readFileSync(new URL('../agents/windows/Install-Runner.ps1',import.meta.url),'utf8');
  const source=/\$launcherSource = @'\r?\n([\s\S]+?)\r?\n'@/.exec(installer)[1];
  const args=['C:\\Windows\\powershell.exe','-File','C:\\Users\\Test User\\Runner.ps1','-Config','C:\\Users\\Test User\\runner.json'];
  let calls=0;
  let exit;
  runInNewContext(source,{
    WScript:{Arguments:{length:args.length,Item:index=>args[index]},Quit:code=>{exit=code;}},
    ActiveXObject:function(name){
      assert.equal(name,'WScript.Shell');
      return {Run(command,window,wait){
        calls++;
        assert.equal(command,args.map(value=>'"'+value+'"').join(' '));
        assert.equal(window,0);
        assert.equal(wait,true);
        return 7;
      }};
    }
  });
  assert.equal(calls,1);
  assert.equal(exit,7);
});

test('bulk agent updates queue each older registered channel only once',t=>{
  const f=setup(t,{agentRelease:'2.0.34'});
  for (const [host,channel,agentVersion] of [
    ['one','windows-update','2.0.30'],['one','winget','2.0.32'],['two','windows-update','2.0.34']
  ]) {
    const token=f.register(host,channel);
    f.api('runner/poll',{agentVersion},token);
  }
  assert.deepEqual(f.api('schedule/agent-update',{all:true}),{queued:2});
  assert.deepEqual(f.api('schedule/agent-update',{all:true}),{queued:0});
  assert.deepEqual(f.api('schedule/agents').runners.filter(row=>row.update_requested!=null).map(row=>row.host),['one','one']);
});

test('Trivy queues independently, authenticates the Linux host and records daily scan outcomes',t=>{
  const f=setup(t);
  const data=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
  data.hosts.push({id:'linux',name:'Lab Linux',os:'Linux',site:'QA',group:'QA',env:'Test'});
  f.db.prepare('UPDATE rollout_workspace SET payload=?').run(JSON.stringify(data));
  const linux=f.register('linux','linux'), windows=f.register('one','windows-update');
  const inventory={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]};
  const scan=(token,options)=>f.api('runner/poll',options,token);
  const info=()=>f.api('schedule/vulnerabilities',null,null,{host:'linux'});
  assert.equal(info().hosts[0].available,false);
  assert.equal(info().hosts[0].capabilityStatus,'awaiting');
  assert.throws(()=>scan(windows,{trivy:{action:'claim'}}),/registered Linux/);
  scan(linux,{inventory,trivyAvailable:true});
  assert.equal(info().hosts[0].available,true);
  assert.equal(info().hosts[0].capabilityStatus,'ready');
  assert.equal(info().hosts[0].status,null);
  assert.equal(scan(linux,{trivyAvailable:true}).trivyDue,undefined);
  f.api('schedule/vulnerabilities',{host:'linux',action:'scan'});
  f.plan('reboot',['linux']);
  f.advance(minute);
  const patchJob=scan(linux,{trivyAvailable:true,reserveJob:true});
  assert.ok(patchJob.job);
  assert.equal(patchJob.trivyDue,undefined);
  assert.equal(f.claim(linux,patchJob.job),true);
  assert.equal(scan(linux,{trivy:{action:'claim'}}).id,null);
  f.api('runner/report',{id:patchJob.job.id,state:'verified',message:'Restart verified'},linux);
  f.advance(minute);
  assert.equal(scan(linux,{inventory,trivyAvailable:true}).trivyDue,true);
  const {id}=scan(linux,{trivy:{action:'claim'}});
  assert.ok(id);
  assert.equal(scan(linux,{trivy:{action:'claim'}}).id,null);
  assert.throws(()=>scan(linux,{trivy:{action:'report',id:'invalid',report:{}}}),/expired/);
  const report={status:'completed',total:1,findings:[{id:'CVE-EXAMPLE',package:'curl',installed:'1',fixed:'2',severity:'HIGH'}]};
  assert.equal(scan(linux,{trivy:{action:'report',id,report}}).accepted,true);
  assert.equal(info().report.findings[0].package,'curl');
  assert.equal(info().hosts[0].next,null);
});

test('central Trivy accepts package evidence and completes a queued scan after a server restart',t=>{
  const f=setup(t,{centralTrivy:true});
  const data=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
  data.hosts.push({id:'linux',name:'Lab Linux',os:'Linux',site:'QA',group:'QA',env:'Test'});
  f.db.prepare('UPDATE rollout_workspace SET payload=?').run(JSON.stringify(data));
  const linux=f.register('linux','linux');
  const inventory={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]};
  f.api('runner/poll',{inventory,trivyEvidence:true},linux);
  f.api('schedule/vulnerabilities',{host:'linux',action:'scan'});
  assert.equal(f.api('runner/poll',{trivyEvidence:true},linux).trivyMode,'central');
  const {id}=f.api('runner/poll',{trivy:{action:'claim'}},linux);
  const input={distro:'debian',release:'12',arch:'x86_64',state:'complete',
    packages:[['libcurl4','1:8.1-3+deb12u1','amd64','curl','8.1','3+deb12u1','1']]};
  const sbom=makeSbom(input);
  assert.match(sbom.components[1].purl,/pkg:deb\/debian\/libcurl4@8.1-3%2Bdeb12u1\?.*epoch=1/);
  assert.ok(sbom.components[1].properties.some(item=>item.name.endsWith('SrcName') && item.value==='curl'));
  assert.ok(sbom.components[1].properties.some(item=>item.name.endsWith('SrcEpoch') && item.value==='1'));
  const evidence=gzipSync(JSON.stringify(input)).toString('base64');
  assert.equal(f.api('runner/poll',{trivy:{action:'evidence',id,evidence}},linux).accepted,true);
  const restarted=scheduler(f.db,f.time,{centralTrivy:true});
  const pending=restarted.nextTrivy();
  assert.deepEqual(JSON.parse(pending.payload),input);
  restarted.saveTrivy(pending.host,pending.id,{status:'completed',total:0,findings:[],source:'central',packages:1});
  assert.equal(restarted.nextTrivy(),undefined);
  assert.equal(f.api('schedule/vulnerabilities',null,null,{host:'linux'}).report.source,'central');
});

test('Trivy scans can be cancelled and retried after agent or scanner interruptions',t=>{
  const f=setup(t,{centralTrivy:true});
  const data=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
  data.hosts.push({id:'linux',name:'Lab Linux',os:'Linux',site:'QA',group:'QA',env:'Test'});
  f.db.prepare('UPDATE rollout_workspace SET payload=?').run(JSON.stringify(data));
  const linux=f.register('linux','linux');
  const inventory={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]};
  const poll=body=>f.api('runner/poll',body,linux);
  const details=()=>f.api('schedule/vulnerabilities',null,null,{host:'linux'});
  poll({inventory,trivyEvidence:true});
  f.api('schedule/vulnerabilities',{host:'linux',action:'scan'});
  poll({trivyEvidence:true});
  const first=poll({trivy:{action:'claim'}}).id;
  assert.ok(first);
  assert.equal(details().hosts.find(host=>host.id==='linux').running,true);

  f.api('schedule/vulnerabilities',{host:'linux',action:'cancel'});
  assert.equal(details().hosts.find(host=>host.id==='linux').queued,false);
  assert.equal(details().hosts.find(host=>host.id==='linux').running,false);
  assert.throws(()=>poll({trivy:{action:'evidence',id:first,evidence:'bad'}}),/expired/);

  f.api('schedule/vulnerabilities',{host:'linux',action:'retry'});
  assert.equal(details().hosts.find(host=>host.id==='linux').queued,true);
  poll({trivyEvidence:true});
  const second=poll({trivy:{action:'claim'}}).id;
  assert.ok(second);
  assert.notEqual(second,first);
  f.schedule.saveTrivy('linux',second,{status:'failed',total:0,findings:[],source:'central',reason:'temporary failure'});
  assert.equal(details().hosts.find(host=>host.id==='linux').status,'failed');
  assert.equal(details().hosts.find(host=>host.id==='linux').queued,false);

  f.api('schedule/vulnerabilities',{host:'linux',action:'retry'});
  assert.equal(details().hosts.find(host=>host.id==='linux').queued,true);
  assert.equal(details().report.status,'failed');
});

test('a verification scan can run while maintenance awaits review without unblocking installs',t=>{
  const f=setup(t,{centralTrivy:true});
  const data=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
  data.hosts.push({id:'linux',name:'Lab Linux',os:'Linux',site:'QA',group:'QA',env:'Test'});
  f.db.prepare('UPDATE rollout_workspace SET payload=?').run(JSON.stringify(data));
  const linux=f.register('linux','linux');
  const poll=body=>f.api('runner/poll',body,linux);
  poll({inventory:{system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]},trivyEvidence:true});
  f.plan('linux',['linux']);
  f.advance(minute);
  const job=poll({reserveJob:true});
  assert.ok(job.job);
  assert.equal(f.api('runner/poll',{claim:{id:job.job.id,reservation:job.job.reservation}},linux).accepted,true);
  f.api('runner/report',{id:job.job.id,state:'unknown',message:'The interrupted update needs verification.'},linux);

  f.api('schedule/vulnerabilities',{host:'linux',action:'scan'});
  f.advance(minute);
  const scanOffer=poll({trivyEvidence:true,inventory:{system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]}});
  assert.equal(scanOffer.trivyDue,true);
  assert.equal(scanOffer.job,null);
  const scan=poll({trivy:{action:'claim'}});
  assert.ok(scan.id);
  assert.equal(f.poll(linux),null,'unknown maintenance must still prevent a second package operation');

  f.api('schedule/release',{id:job.job.id,host:'linux',state:'unknown',confirmed:true});
  assert.deepEqual(f.api('runner/report',{id:job.job.id,state:'failed',message:'Late retry after operator release.'},linux),
    {ok:true,stale:true});
  assert.equal(f.results(job.job.id)[0].state,'action');
});

test('a Go agent with a damaged journal reports the interrupted job and requests fresh inventory',t=>{
  const f=setup(t,{centralTrivy:true});
  const data=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
  data.hosts.push({id:'linux',name:'Lab Linux',os:'Linux',site:'QA',group:'QA',env:'Test'});
  f.db.prepare('UPDATE rollout_workspace SET payload=?').run(JSON.stringify(data));
  const linux=f.register('linux','linux'), inventory={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]};
  f.api('runner/poll',{agentRuntime:'go',agentVersion:'2.0.87',inventory,trivyEvidence:true},linux);
  f.plan('linux',['linux']);
  f.advance(minute);
  const job=f.api('runner/poll',{agentRuntime:'go',agentVersion:'2.0.87',reserveJob:true},linux).job;
  assert.ok(job);
  assert.equal(f.api('runner/poll',{claim:{id:job.id,reservation:job.reservation}},linux).accepted,true);
  f.api('schedule/vulnerabilities',{host:'linux',action:'scan'});

  const recovery=f.api('runner/poll',{agentRuntime:'go',agentVersion:'2.0.87',trivyEvidence:true,
    agentRecovery:{journalInvalid:true}},linux);
  assert.equal(recovery.inventoryDue,true);
  assert.equal(f.results(job.id)[0].state,'unknown');
  const refreshed=f.api('runner/poll',{agentRuntime:'go',agentVersion:'2.0.87',trivyEvidence:true,inventory},linux);
  assert.equal(refreshed.inventoryAccepted,true);
  assert.equal(refreshed.trivyDue,true);
  assert.ok(f.api('runner/poll',{trivy:{action:'claim'}},linux).id);
  assert.equal(f.poll(linux),null,'unknown operation remains blocked from retry until verified');
});

test('an unconfirmed job queues a fresh status scan and cannot be released on stale evidence',t=>{
  const f=setup(t);
  const data=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
  data.hosts.push({id:'linux',name:'Lab Linux',os:'Linux',site:'QA',group:'QA',env:'Test'});
  f.db.prepare('UPDATE rollout_workspace SET payload=?').run(JSON.stringify(data));
  const linux=f.register('linux','linux'),inventory={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]};
  f.api('runner/poll',{agentRuntime:'go',agentVersion:'2.0.87',inventory},linux);
  f.plan('linux',['linux']);f.advance(minute);
  const job=f.api('runner/poll',{agentRuntime:'go',agentVersion:'2.0.87',reserveJob:true},linux).job;
  f.api('runner/poll',{claim:{id:job.id,reservation:job.reservation}},linux);
  f.api('runner/report',{id:job.id,state:'unknown',message:'Agent restarted during installation.'},linux);
  assert.ok(f.db.prepare('SELECT scan_requested FROM runner_inventory WHERE host=? AND channel=?').get('linux','linux').scan_requested);
  assert.throws(()=>f.api('schedule/release',{id:job.id,host:'linux',state:'unknown',confirmed:true}),/fresh, complete inventory/);
  const status=f.api('schedule/rollout').statuses.find(row=>row.host==='linux');
  assert.equal(status.state,'Verification pending');
  assert.equal(status.nextAction,'Wait for agent contact');

  f.advance(minute);
  f.api('runner/poll',{agentRuntime:'go',agentVersion:'2.0.87',inventory},linux);
  const refreshed=f.api('schedule/rollout').statuses.find(row=>row.host==='linux');
  assert.equal(refreshed.state,'Verification pending');
  assert.equal(refreshed.nextAction,'Review inventory and confirm the host is idle before release');
  f.advance(minute);
  f.api('runner/poll',{inventoryFailure:'The next scan failed.'},linux);
  assert.equal(f.api('schedule/result',null,null,{id:job.id}).rows[0].verification,'failed');
  assert.throws(()=>f.api('schedule/release',{id:job.id,host:'linux',state:'unknown',confirmed:true}),/fresh, complete inventory/);
  f.advance(minute);
  f.api('runner/poll',{inventory},linux);
  assert.deepEqual(f.api('schedule/release',{id:job.id,host:'linux',state:'unknown',confirmed:true}),{ok:true});
});

test('central scan cannot report success when the scanner reads fewer packages',async t=>{
  const folder=mkdtempSync(join(tmpdir(),'patchplan-test-scanner-'));
  t.after(()=>rmSync(folder,{recursive:true,force:true}));
  const executable=join(folder,'trivy'), publicCA=join(folder,'public.pem');
  writeFileSync(publicCA,rootCertificates[0]);
  writeFileSync(executable,`#!/bin/sh
printf '%s' '{"Results":[{"Class":"os-pkgs","Packages":[{"Name":"curl"}]}]}'
`,{mode:0o700});
  const result=await scanPackageEvidence({distro:'ubuntu',release:'24.04',arch:'amd64',state:'complete',
    packages:[['curl','1','amd64','curl','1','',''],['bash','2','amd64','bash','2','','']]},executable,folder,{publicCA});
  assert.equal(result.status,'partial');
  assert.equal(result.packages,2);
});

test('central Trivy classifies findings from the installed kernel and other package scopes',async t=>{
  const folder=mkdtempSync(join(tmpdir(),'patchplan-test-scopes-'));
  t.after(()=>rmSync(folder,{recursive:true,force:true}));
  const executable=join(folder,'trivy'), publicCA=join(folder,'public.pem');
  writeFileSync(publicCA,rootCertificates[0]);
  const names=['linux-image-6.8.0-155-generic','linux-modules-6.8.0-151-generic','linux-headers-6.8.0-155','curl'];
  const packages=names.map(name=>[name,'1','amd64',name,'1','','']);
  const rows=names.map((name,i)=>({PkgName:name,InstalledVersion:i===0?'0:1':'1',VulnerabilityID:'CVE-2026-'+i,Severity:'HIGH'}));
  packages.push(['curl','2','amd64','curl','2','','']);
  rows.push({...rows[0],InstalledVersion:'1',Severity:'CRITICAL',FixedVersion:'2'},
    {...rows[3],InstalledVersion:'2',VulnerabilityID:rows[0].VulnerabilityID},
    {...rows[3],VulnerabilityID:rows[0].VulnerabilityID});
  const report={Results:[{Class:'os-pkgs',PackageCount:packages.length,Vulnerabilities:rows}]};
  writeFileSync(executable,`#!/bin/sh
printf '%s' '${JSON.stringify(report)}'
`,{mode:0o700});
  const result=await scanPackageEvidence({distro:'ubuntu',release:'24.04',arch:'amd64',state:'complete',
    runningKernel:'6.8.0-155-generic',packages},executable,folder,{publicCA});
  assert.equal(result.runningKernelMatched,true);
  assert.deepEqual(result.findings.map(row=>row.scope),['running','other-kernel','build','other','other','other']);
  assert.equal(result.total,6);
  assert.equal(result.uniqueCves,4);
  assert.equal(result.findings[0].severity,'CRITICAL');
  assert.equal(result.findings[0].fixed,'2');
  assert.equal(result.scopeCounts.other,2);
});

test('Trivy uses the data cache for temporary downloads and reports sanitized storage errors',async t=>{
  const folder=mkdtempSync(join(tmpdir(),'patchplan-test-scanner-'));
  t.after(()=>rmSync(folder,{recursive:true,force:true}));
  const executable=join(folder,'trivy'), publicCA=join(folder,'public.pem');
  writeFileSync(publicCA,rootCertificates[0]);
  writeFileSync(executable,`#!/bin/sh
[ "$TMPDIR" = "$PWD" ] || exit 99
case "$TMPDIR" in "$3"/work-*) ;; *) exit 98 ;; esac
printf '%s' 'failed to download: no space left on device (private registry metadata)' >&2
exit 1
`,{mode:0o700});
  const result=await scanPackageEvidence({distro:'ubuntu',release:'24.04',arch:'amd64',state:'complete',
    packages:[['curl','1','amd64','curl','1','','']]},executable,folder,{publicCA});
  assert.equal(result.status,'failed');
  assert.match(result.reason,/ran out of space/);
  assert.doesNotMatch(result.reason,/private/);
});

test('Trivy uses its public CA bundle plus a configured proxy CA and rejects malformed PEM',async t=>{
  const folder=mkdtempSync(join(tmpdir(),'patchplan-test-scanner-'));
  t.after(()=>rmSync(folder,{recursive:true,force:true}));
  const executable=join(folder,'trivy'), publicCA=join(folder,'public.pem'), extraCA=join(folder,'extra.pem');
  writeFileSync(publicCA,rootCertificates[0]);
  writeFileSync(extraCA,rootCertificates[1]);
  writeFileSync(executable,`#!/bin/sh
[ "$(grep -c -- 'BEGIN CERTIFICATE' "$SSL_CERT_FILE")" -eq 2 ] || exit 1
[ "$SSL_CERT_FILE" = "$TMPDIR/registry-ca.pem" ] || exit 2
printf '%s' '{"Results":[{"Class":"os-pkgs","Packages":[{"Name":"curl"}]}]}'
`,{mode:0o700});
  const evidence={distro:'ubuntu',release:'24.04',arch:'amd64',state:'complete',
    packages:[['curl','1','amd64','curl','1','','']]};
  assert.equal((await scanPackageEvidence(evidence,executable,folder,{publicCA,extraCA})).status,'completed');
  writeFileSync(extraCA,'invalid');
  const failure=await scanPackageEvidence(evidence,executable,folder,{publicCA,extraCA});
  assert.equal(failure.status,'failed');
  assert.match(failure.reason,/extra Trivy CA file/);
});

test('scheduled Trivy scans enforce Linux scope, concurrency and central completion',t=>{
  const f=setup(t,{centralTrivy:true});
  assert.throws(()=>f.plan('trivy'),/operating system/);
  f.db.exec("UPDATE rollout_workspace SET payload=json_set(payload,'$.hosts[0].os','Linux','$.hosts[1].os','Linux')");
  const tokens=['one','two'].map(host=>f.register(host,'linux'));
  const inventory={system:{},updateState:'ok',repoState:'ok',updates:[],repos:[]};
  const scanPoll=token=>f.api('runner/poll',{inventory,trivyEvidence:true},token);
  const claim=token=>f.api('runner/poll',{trivy:{action:'claim'}},token).id;
  const plan=f.plan('trivy',['one','two']);
  assert.equal(scanPoll(tokens[0]).trivyDue,undefined);
  f.advance(minute);
  for (const token of tokens) assert.equal(scanPoll(token).trivyMode,'central');
  const first=claim(tokens[0]);
  assert.ok(first);
  assert.equal(claim(tokens[1]),null);
  const restarted=scheduler(f.db,f.time,{centralTrivy:true});
  restarted.saveTrivy('one',first,{status:'completed',total:1,findings:[
    {id:'DEMO',package:'sample',installed:'1',severity:'HIGH'}],source:'central'});
  const second=claim(tokens[1]);
  assert.ok(second);
  f.advance(11*minute);
  restarted.tick();
  const run=f.db.prepare('SELECT id FROM schedule_run WHERE plan_id=?').get(plan);
  assert.deepEqual(f.results(run.id).map(r=>r.state),['scanned','failed']);
});

test('partial Windows coverage can have offers and host installs are atomic and retryable',t=>{
  const f=setup(t), token=f.register('one','windows-update'), winget=f.register('one','winget');
  const snapshot={system:{},updateState:'ok',repoState:'ok',repos:[],updates:[{id:'KB123456',candidate:'2'}]};
  f.poll(token,{inventory:snapshot});
  const overview=f.api('schedule/overview');
  assert.equal(overview.stats.pending,1);
  assert.equal(overview.stats.incomplete,2);
  assert.equal(f.api('schedule/inventory').coverage.one.complete,false);
  const body={host:'one',channels:['windows-update','winget'],confirmed:true,requestId:'host-update-request-1'};
  assert.throws(()=>f.api('schedule/install-all',body),/channel changed/);
  assert.equal(f.db.prepare('SELECT count(*) n FROM schedule_plan').get().n,0);
  f.poll(winget,{inventory:{...snapshot,updates:[{id:'Example.App'}]}});
  const result=f.api('schedule/install-all',body);
  assert.equal(result.ids.length,2);
  assert.deepEqual(f.api('schedule/install-all',body),result);
});

test('pilot rollout waits for a new complete channel report and pauses on failure',t=>{
  for (const fail of [true,false]) {
    const f=setup(t), pilot=f.register('one','windows-update'), production=f.register('two','windows-update');
    f.inventory(pilot); f.inventory(production);
    const payload={name:'Pilot rollout',action:'windows-update',targets:['one','two'],pilots:['one'],window:60,parallel:2,
      wall:wallTime(f.time()+minute),repeat:'daily',scope:'selected',all:true};
    f.api('schedule/plans',payload);
    f.advance(minute);
    assert.equal(f.poll(production),null);
    const job=f.poll(pilot);
    assert.ok(job && f.claim(pilot,job));
    f.api('runner/report',{id:job.id,state:fail?'failed':'installed',message:'Test outcome'},pilot);
    assert.equal(f.poll(production),null);
    f.advance(minute);
    f.poll(pilot,{inventory:{system:{},repos:[],updateState:'ok',repoState:'ok',total:0,updates:[]}});
    assert.equal(Boolean(f.poll(production)),!fail);
    assert.equal(f.api('schedule').runs[0].gateState,fail?'paused':'released');
    if (fail) assert.equal(f.api('schedule').plans[0].next_due,null);
  }
});

test('dynamic group membership is resolved at execution and run history keeps the original targets',t=>{
  const f=setup(t), plan=f.api('schedule/plans',{name:'Dynamic',action:'winget',group:'QA',site:'QA',env:'Test',
    dynamic:true,scope:'group',window:30,parallel:1,wall:wallTime(f.time()+minute),repeat:'daily',all:true});
  const workspace=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
  workspace.hosts[0].group='Pilot';
  const save=()=>f.db.prepare('UPDATE rollout_workspace SET payload=?').run(JSON.stringify(workspace));
  save();
  assert.deepEqual(f.api('schedule/targets',null,null,{id:plan.id}).targets.map(h=>h.id),['two']);
  f.advance(minute);
  const run=f.api('schedule').runs[0];
  workspace.hosts[0].group='QA'; save();
  assert.deepEqual(f.results(run.id).map(h=>h.host),['two']);
});

test('offers survive partial inventories and exceptions require capable agents',t=>{
  const f=setup(t), token=f.register('one','winget');
  const scan=(updates,updateState)=>f.poll(token,{inventory:{system:{},repos:[],repoState:'ok',updates,updateState}});
  scan([{id:'Example.App',candidate:'2'}],'ok');
  f.advance(minute);
  scan([],'partial');
  assert.equal(f.db.prepare('SELECT resolved FROM offer_history').get().resolved,null);
  scan([],'ok');
  assert.equal(f.db.prepare('SELECT resolved FROM offer_history').get().resolved,f.time());
  f.api('schedule/exceptions',{channel:'winget',package:'Example.App',group:'QA',reason:'Pilot regression',expires:f.time()+60*minute});
  f.plan('winget');f.advance(minute);
  assert.equal(f.poll(token),null);
  scan([],'ok');
  f.plan('winget');f.advance(minute);
  assert.deepEqual(f.poll(token,{reserveJob:true,packageExceptions:true}).excluded,['Example.App']);
});

test('existing Trivy intervals migrate once and retain their next due time',t=>{
  const f=setup(t);
  const workspace=JSON.parse(f.db.prepare('SELECT payload FROM rollout_workspace').get().payload);
  workspace.hosts[0].os='Linux';
  f.db.prepare('UPDATE rollout_workspace SET payload=?').run(JSON.stringify(workspace));
  f.db.prepare('INSERT INTO trivy_scan(host,interval,next_due) VALUES(?,?,?)').run('one',168,f.time()+minute);
  for (let i=0;i<2;i++) scheduler(f.db,f.time);
  const plans=f.api('schedule').plans;
  assert.equal(plans.length,1);
  assert.equal(plans[0].repeat,'weekly');
  assert.equal(plans[0].next_due,f.time()+minute);
  assert.equal(f.db.prepare('SELECT interval FROM trivy_scan').get().interval,0);
});

test('host start delay applies to every scheduled rollout',t=>{
  const f=setup(t), one=f.register('one','windows-update'), two=f.register('two','windows-update');
  f.inventory(one); f.inventory(two);
  f.api('schedule/plans',{name:'Staggered patch',action:'windows-update',targets:['one','two'],window:60,
    parallel:2,hostDelay:10,wall:wallTime(f.time()+minute),repeat:'once',scope:'selected',all:true});
  f.advance(minute);
  const first=f.poll(one);
  assert.ok(first);
  assert.equal(f.poll(two),null);
  assert.equal(f.claim(one,first),true);
  assert.equal(f.poll(two),null);
  f.advance(10*minute);
  assert.ok(f.poll(two));
});

test('Windows Update agent can submit central evidence for a manually queued Windows scan', t=>{
  const f=setup(t,{centralTrivy:true});
  const update=f.register('one','windows-update'), winget=f.register('one','winget');
  f.inventory(update);
  f.api('runner/poll',{trivyEvidence:true},update);
  f.api('schedule/vulnerabilities',{host:'one',action:'scan'});
  assert.throws(()=>f.api('runner/poll',{trivy:{action:'claim'}},winget));
  const {id}=f.api('runner/poll',{trivy:{action:'claim'}},update);
  assert.ok(id);
  const evidence={platform:'windows',product:'Professional',build:'26100.25',apps:[]};
  f.api('runner/poll',{trivy:{action:'evidence',id,evidence}},update);
  assert.deepEqual(JSON.parse(f.schedule.nextTrivy().payload),evidence);
  f.schedule.saveTrivy('one',id,{platform:'windows',source:'central',status:'partial',total:0,uniqueCves:0,findings:[],
    scopeCounts:{'windows-os':0,'third-party':0}});
  const report=f.api('schedule/vulnerabilities',null,null,{host:'one'}).report;
  assert.equal(report.platform,'windows');
  assert.deepEqual(report.applications,[]);
  assert.equal(report.scopeCounts,undefined);
});

test('a Windows readiness probe cannot claim maintenance or publish a new agent version', t=>{
  const f=setup(t,{agentRelease:'2.0.101'});
  const token=f.register('one','windows-update');
  const request={windowsRuntimeProbe:true,agentVersion:'2.0.101',reserveJob:true};
  const probe=(secure,credential=token)=>f.schedule.api('/api/runner/poll','POST',request,'Bearer '+credential,
    new URLSearchParams(),'',secure);
  f.plan('reboot');
  f.advance(minute);
  assert.throws(()=>probe(false),/over HTTPS/);
  assert.throws(()=>probe(true,'a'.repeat(64)),/Invalid agent credentials/);
  assert.deepEqual(probe(true),{ok:true});
  const runner=f.db.prepare('SELECT agent_version FROM schedule_runner WHERE host=?').get('one');
  assert.notEqual(runner.agent_version,'2.0.101');
  assert.equal(f.poll(token).action,'reboot');
});

test('2.0.98 Windows Update and WinGet agents are offered the queued 2.0.101 runtime over HTTPS',t=>{
  const f=setup(t,{agentRelease:'2.0.101'});
  for (const channel of ['windows-update','winget']) {
    const token=f.register('one',channel);
    const poll=(body,secure=true)=>f.schedule.api('/api/runner/poll','POST',
      {agentVersion:'2.0.98',...body},'Bearer '+token,new URLSearchParams(),'',secure);
    poll({reserveJob:true});
    const agents=f.api('schedule/agents');
    assert.equal(agents.agentRelease,'2.0.101');
    assert.equal(agents.runners.find(r=>r.channel===channel).update_available,true);
    f.api('schedule/agent-update',{host:'one',channel});
    assert.equal(poll({checkAgentUpdate:true},false).update,null);
    assert.equal(poll({reserveJob:true}).agentUpdateAvailable,true);
    const {update}=poll({checkAgentUpdate:true});
    assert.equal(update.channel,channel);
    assert.equal(update.version,'2.0.101');
    assert.ok(update.files['Runner.ps1']);
    assert.ok(Buffer.byteLength(JSON.stringify({update})) < 2000000);
  }
});

test('a queued journal recovery update preserves an unknown job and refuses a running job', t=>{
  const f=setup(t,{agentRelease:'2.0.109',autoUpdate:true}), token=f.register('one','windows-update');
  const check=(journalRecovery,secure=true)=>f.schedule.api('/api/runner/poll','POST',
    {agentVersion:'2.0.106',checkAgentUpdate:true,journalRecovery},'Bearer '+token,new URLSearchParams(),'',secure);
  check(false);
  f.plan('reboot'); f.advance(minute);
  const job=f.poll(token);
  assert.equal(f.claim(token,job),true);
  f.api('schedule/agent-update',{host:'one',channel:'windows-update'});
  assert.equal(check(true).update,null);
  f.api('runner/report',{id:job.id,state:'unknown',message:'Interrupted'},token);
  assert.equal(check(false).update,null);
  assert.equal(check(true,false).update,null);
  assert.equal(check(true).update.version,'2.0.109');
  assert.equal(f.results(job.id)[0].state,'unknown');
});

test('Windows inventory endpoints omit obsolete vulnerability findings',t=>{
  const f=setup(t,{centralTrivy:true}), token=f.register('one','windows-update');
  f.inventory(token);
  f.api('runner/poll',{trivyEvidence:true},token);
  f.api('schedule/vulnerabilities',{host:'one',action:'scan'});
  const {id}=f.api('runner/poll',{trivy:{action:'claim'}},token);
  const evidence={platform:'windows',product:'Professional',build:'26100.25',apps:[]};
  f.api('runner/poll',{trivy:{action:'evidence',id,evidence}},token);
  assert.equal(f.schedule.nextTrivy('linux'),undefined);
  assert.equal(f.schedule.nextTrivy('windows').id,id);
  const findings=Array.from({length:1501},(_,i)=>({id:'CVE-2000-'+(10000+i),package:'Windows',
    installed:'26100.25',scope:'windows-os'}));
  f.schedule.saveTrivy('one',id,{platform:'windows',source:'central',status:'partial',total:findings.length,
    findings,queueWaitMs:2000,scanDurationMs:500});
  const preview=f.api('schedule/vulnerabilities',null,null,{host:'one'}).report;
  assert.equal(preview.findings,undefined);
  const full=f.api('schedule/vulnerabilities',null,null,{host:'one',full:'1'}).report;
  assert.deepEqual(full,preview);
});

test('blocked Windows journals report contact without claiming or releasing maintenance', t=>{
  const f=setup(t), token=f.register('one','windows-update');
  f.inventory(token);
  f.plan('reboot');
  f.advance(minute);
  assert.deepEqual(f.api('runner/poll',{windowsJournalBlocked:'conflict',reserveJob:true},token),{ok:true});
  const runner=f.db.prepare('SELECT last_seen FROM schedule_runner WHERE host=? AND channel=?').get('one','windows-update');
  assert.equal(runner.last_seen,f.time());
  const job=f.poll(token);
  assert.ok(job);
  assert.equal(f.claim(token,job),true);
  assert.deepEqual(f.api('runner/poll',{windowsJournalBlocked:'unreadable'},token),{ok:true});
  assert.equal(f.results(job.id)[0].state,'running');
});

test('package inventory filters Linux packages and offers without exposing host-local Windows software',t=>{
  const f=setup(t);
  f.db.exec(`UPDATE rollout_workspace SET payload=json_set(payload,'$.hosts[0].os','Linux')`);
  const token=f.register('one','linux');
  f.inventory(token,{system:{os:'Ubuntu 24.04'},repoState:'ok',updateState:'ok',repos:[],
    updates:[{name:'curl (amd64)',id:'curl',current:'1',candidate:'2',security:true}],
    installedPackages:{state:'ok',rows:[{name:'curl:amd64',installed:'1',latest:'2',comparison:'different'},
      {name:'bash',installed:'5',latest:'5',comparison:'current'}]}});
  const report={platform:'windows',status:'completed',applications:[{name:'Editor',publisher:'Vendor',installed:'4'}],
    localApplications:[{name:'Secret',scope:'user',installed:'8'}]};
  f.db.prepare('INSERT INTO trivy_scan(host,received,result) VALUES(?,?,?)').run('two',20,JSON.stringify(report));
  const rows=params=>f.api('schedule/package-inventory',null,null,params).rows;
  assert.equal(rows({}).length,3);
  assert.deepEqual(rows({security:'1',distribution:'Ubuntu',site:'QA',q:'CURL'}).map(r=>[r.name,r.state,r.latest]),[['curl:amd64','offered','2']]);
  assert.equal(rows({os:'Windows',q:'Vendor'}).length,1);
  assert.equal(rows({scope:'user'}).length,0);
  assert.equal(rows({host:'two',scope:'user'}).length,0);
  assert.equal(rows({identity:'bash',scope:'linux'})[0].installed,'5');
});
