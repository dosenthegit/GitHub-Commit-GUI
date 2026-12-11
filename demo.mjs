import { DatabaseSync } from 'node:sqlite';
import { readFileSync } from 'node:fs';
import { example, agentStatus } from './public/model.js';
import { reports } from './reports.mjs';
import { scheduler, InputError } from './schedule.mjs';

const hour = 3600000;
const ubuntu = 'http://archive.ubuntu.com';
const debian = 'https://deb.debian.org';
const rocky = 'https://dl.rockylinux.org';
const microsoft = 'https://www.catalog.update.microsoft.com';
const winget = 'https://cdn.winget.microsoft.com';

function source(name,kind,address,suite) {
  return {name,kind,address,suite,status:'Active'};
}

function linuxProfile(host) {
  if (host.osVersion.startsWith('Debian')) return {
    os:'Debian GNU/Linux',version:'12',kernel:'6.1.0-39-amd64',address:debian,suite:'bookworm',
    lib:'libssl3',before:'3.0.17-1~deb12u2',after:'3.0.17-1~deb12u3',curl:'7.88.1-10+deb12u12',
    curlNext:'7.88.1-10+deb12u13',sudo:'1.9.13p3-1+deb12u2',bash:'5.2.15-2+b9'
  };
  if (host.osVersion.startsWith('Rocky')) return {
    os:'Rocky Linux',version:'9.6',kernel:'5.14.0-570.23.1.el9_6.x86_64',address:rocky,suite:'baseos',
    lib:'openssl-libs',before:'3.2.2-6.el9_5',after:'3.2.2-6.el9_5.1',curl:'7.76.1-31.el9',
    curlNext:'7.76.1-31.el9_6.1',sudo:'1.9.5p2-10.el9',bash:'5.1.8-9.el9',rpm:true
  };
  return {
    os:'Ubuntu',version:'24.04 LTS',kernel:'6.8.0-79-generic',address:ubuntu,suite:'noble',
    lib:'libssl3t64',before:'3.0.13-0ubuntu3.5',after:'3.0.13-0ubuntu3.6',curl:'8.5.0-2ubuntu10.5',
    curlNext:'8.5.0-2ubuntu10.6',sudo:'1.9.15p5-3ubuntu5.24.04.1',bash:'5.2.21-2ubuntu4'
  };
}

function linuxInventory(profile, needsUpdates, index) {
  const {lib,before,after,curl,curlNext,sudo,bash,version,os,address,suite,kernel,rpm} = profile;
  const securitySuite = rpm ? suite : suite+'-security/main';
  const baseSuite = rpm ? suite : suite+'/main';
  const repos = [source(rpm?'BaseOS':'Main repository',rpm?'DNF':'APT',address,baseSuite),
    source(rpm?'AppStream':'Security repository',rpm?'DNF':'APT',address,rpm?'appstream':securitySuite)];
  const packages = [
    {name:'openssl',old:before,new:after,security:true},
    {name:lib,old:before,new:after,security:true},
    {name:'curl',old:curl,new:index%3===0?curlNext:curl},
    {name:'sudo',old:sudo,new:sudo},
    {name:'bash',old:bash,new:bash}
  ];
  const updates = [], rows = [];
  for (const pkg of packages) {
    const installed=needsUpdates?pkg.old:pkg.new;
    const different=installed!==pkg.new;
    if (different) updates.push({id:pkg.name,name:pkg.name,current:installed,candidate:pkg.new,security:pkg.security,
      source:address+' · '+(pkg.security?securitySuite:baseSuite),category:pkg.security?'Security':'Bug fix'});
    rows.push({id:pkg.name,name:pkg.name,installed,latest:pkg.new,candidate:pkg.new,comparison:different?'different':'current',
      installedRepos:[0],updateRepos:[pkg.security?1:0],latestSource:address+' · '+(pkg.security?securitySuite:baseSuite)});
  }
  if (!rpm && suite==='noble' && index%5===0) {
    repos.push(source('Backports','APT',address,'noble-backports/main'));
    rows.push({name:'libdw1t64',installed:'0.190-1.1build4',latest:'0.192-2~bpo24.04.1',candidate:'0.190-1.1build4',
      comparison:'different',installedRepos:[0],updateRepos:[],latestSource:address+' · noble-backports/main'});
  }
  return {system:{os,version,kernel},repos,updates,packageComparison:true,
    [rpm?'installedPackages':'repoPackages']:{state:'ok',rows,total:rows.length}};
}

function windowsInventory(host, channel, needsUpdates, index) {
  const is2025=host.osVersion==='Server 2025', build=is2025?'26100':'20348';
  const system={os:'Windows '+host.osVersion,version:'10.0.'+build,kernel:build};
  if (channel==='winget') {
    const apps=[
      {id:'7zip.7zip',name:'7-Zip',current:'24.09',candidate:'25.01'},
      {id:'Git.Git',name:'Git',current:'2.49.0',candidate:'2.51.0'},
      {id:'Notepad++.Notepad++',name:'Notepad++',current:'8.8.2',candidate:'8.8.2'}
    ];
    const updates=needsUpdates?apps.filter(app=>app.current!==app.candidate).slice(0,index%2+1)
      .map(app=>({...app,source:'WinGet community',category:'Application update'})):[];
    const rows=apps.map(app=>{
      const update=updates.some(item=>item.id===app.id);
      return {id:app.id,name:app.name,installed:update?app.current:app.candidate,latest:app.candidate,
        comparison:update?'different':'current',latestSource:'WinGet community'};
    });
    return {system,repos:[source('WinGet community','WinGet',winget,'winget')],updates,
      packageComparison:true,installedPackages:{state:'ok',rows,total:rows.length}};
  }
  const offered=is2025?'KB5065426':'KB5065432';
  const previous=is2025?'KB5063878':'KB5063880';
  const label='Cumulative update for Windows '+host.osVersion;
  const rows=[{id:needsUpdates?previous:offered,name:label,installed:needsUpdates?previous:offered,
    latest:needsUpdates?offered:'',latestSource:'Windows Update',comparison:needsUpdates?'different':'unknown'}];
  const updates=needsUpdates?[{id:offered,name:label,current:previous,candidate:offered,source:'Windows Update',
    category:'Security update',security:true,reboot:true}]:[];
  return {system,repos:[source('Windows Update','Windows Update',microsoft,'')],updates,
    packageComparison:true,installedPackages:{state:'ok',rows,total:rows.length}};
}

function seedIssues(db, hosts, time) {
  const cases = [
    {host:'h0',channel:'linux',state:'failed',packages:['openssl'],hours:24,message:'APT could not refresh the package indexes.'},
    {host:'h1',channel:'windows-update',state:'action',packages:['KB5065432'],hours:48,message:'Windows Update requires a restart before it can continue.'},
    {host:'h2',channel:'linux',state:'failed',packages:['curl'],hours:192,message:'The package manager exited with a dependency error.'}
  ];
  const addPlan=db.prepare(`INSERT INTO schedule_plan (id,name,action,packages,targets,wall,repeat,window_minutes,parallel)
    VALUES (?,?,?,?,?,'','once',60,1)`);
  const addRun=db.prepare(`INSERT INTO schedule_run (id,plan_id,due,deadline,name,action,packages)
    VALUES (?,?,?,?,?,?,?)`);
  const addResult=db.prepare(`INSERT INTO schedule_result (run_id,host,hostname,channel,state,started,finished,report) VALUES (?,?,?,?,?,?,?,?)`);
  for (const [index,row] of cases.entries()) {
    const host=hosts.find(h=>h.id===row.host);
    const id='sample-maintenance-'+index;
    const name='Sample '+(row.channel==='linux'?'Linux':'Windows')+' maintenance';
    const packages=JSON.stringify(row.packages), started=time-row.hours*hour;
    addPlan.run(id,name,row.channel,packages,JSON.stringify([{id:host.id,name:host.name,channel:row.channel}]));
    addRun.run(id,id,started,started+hour,name,row.channel,packages);
    addResult.run(id,host.id,host.name,row.channel,row.state,started,started+600000,JSON.stringify({message:row.message}));
  }
}

function seed(time) {
  const db=new DatabaseSync(':memory:');
  db.exec(readFileSync(new URL('./drizzle/0000_workspace.sql',import.meta.url),'utf8'));
  const workspace=example();
  db.prepare('INSERT INTO rollout_workspace (id,revision,payload) VALUES (1,1,?)').run(JSON.stringify(workspace));
  let received=time;
  const ops=scheduler(db,()=>received);
  const api=(path,body,token)=>ops.api(path,'POST',body,token?'Bearer '+token:undefined,new URLSearchParams());
  workspace.hosts.forEach((host,index)=>{
    const contact=agentStatus(host,workspace.threshold,time);
    if (contact==='Missing agent' || contact==='Unknown') return;
    const stale=contact==='Not reporting';
    received=Date.parse(host.report)-hour/2;
    const channels=host.os==='Linux'?['linux']:index%3?['windows-update','winget']:['windows-update'];
    for (const channel of channels) {
      const needsUpdates=!stale && (index%4<2 || index===2 || host.osVersion==='Server 2025');
      const snapshot=host.os==='Linux'?linuxInventory(linuxProfile(host),needsUpdates,index):windowsInventory(host,channel,needsUpdates,index);
      const partial=!stale && index%7===5;
      const system={hostname:host.name,arch:'x86_64',cpu:'Intel Xeon Virtual CPU',cores:4+index%4,ram:16*2**30,
        diskName:host.os==='Windows'?'C:':'/',diskTotal:128*2**30,diskFree:(73+index%13)*2**30,
        ips:['192.0.2.'+(index+10)],boot:received-4*24*hour,...snapshot.system};
      const {token}=api('/api/schedule/runner',{host:host.id,channel});
      api('/api/runner/poll',{inventory:{...snapshot,system,total:snapshot.updates.length,repoState:'ok',updateState:partial?'partial':'ok',
        notes:partial?['This sample scan returned partial results.']:[]}},token);
    }
  });
  const sampleScan=db.prepare('INSERT OR REPLACE INTO trivy_scan(host,received,result) VALUES(?,?,?)');
  workspace.hosts.filter(host=>host.os==='Linux').forEach((host,index)=>{
    const status=['completed','partial','failed','completed'][index%4];
    const findings=index%4<2?[{id:'DEMO-ADVISORY-001',title:'Sample package advisory',package:'sample-library',installed:'1.0',fixed:'1.1',severity:'HIGH'}]:[];
    sampleScan.run(host.id,time-hour,JSON.stringify({status,findings,total:findings.length,
      reason:status==='failed'?'Sample database download failure':status==='partial'?'Sample incomplete package inventory':''}));
  });
  seedIssues(db,workspace.hosts,time);
  const reporting=reports(db,ops.reportInventory,{});
  return {db,api(path,params){
    received=Date.now();
    if (path.startsWith('/api/demo/schedules')) return ops.api(path.replace('/api/demo/schedules','/api/schedule'),'GET',{},undefined,params);
    if (path==='/api/demo/reports') return {options:reporting.options(),hostCount:workspace.hosts.length};
    if (path==='/api/demo/reports/pdf') return reporting.preview(params);
    return ops.api(path.replace('/api/demo/','/api/schedule/'),'GET',{},undefined,params);
  }};
}

const routes=new Set(['/api/demo/package-inventory','/api/demo/vulnerabilities','/api/demo/agents','/api/demo/schedules','/api/demo/schedules/result','/api/demo/schedules/targets','/api/demo/inventory','/api/demo/overview','/api/demo/patches','/api/demo/patches/hosts','/api/demo/reports','/api/demo/reports/pdf']);
let sample, sampledAt=0;

export function demoApi(path, method, params) {
  if (!routes.has(path)) throw new InputError('Demo view not found.',404);
  if (method!=='GET') throw new InputError('Demo data is read-only.',405);
  const now=Date.now();
  if (!sample || now-sampledAt>=hour/2) {
    const previous=sample;
    sample=seed(now);
    sampledAt=now;
    previous?.db.close();
  }
  return sample.api(path,params);
}
