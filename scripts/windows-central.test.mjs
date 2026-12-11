import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {vulnerabilities} from '../vulnerabilities.mjs';
import {decodeWindowsEvidence,windowsInventory} from '../windows-central.mjs';

test('Windows software lookup reuses previous reports and retains last inventory across collection failures',()=>{
  const db=new DatabaseSync(':memory:');
  const service=vulnerabilities(db,true);
  const hosts=['a','b','c'].map(id=>({id,name:id,os:'Windows'}));
  function collect(host,apps,now) {
    service.contact(host,true,now);
    service.configure(host,{action:'scan'},now);
    const {id}=service.claim(host,now);
    const evidence=decodeWindowsEvidence(apps?{platform:'windows',build:'123.1',product:'Pro',apps}:{platform:'windows',failed:true});
    service.save(host,{id,report:windowsInventory(evidence)},now);
  }
  collect('a',[['Vendor','Editor 1.0','1.0']],10);
  const legacy={platform:'windows',status:'partial',applications:[{publisher:'VENDOR',name:'Editor 2.0',installed:'2.0'}],findings:[{}]};
  db.prepare('INSERT INTO trivy_scan(host,received,result) VALUES(?,?,?)').run('b',15,JSON.stringify(legacy));
  collect('c',[['Other','Editor 3.0','3.0']],20);
  collect('a',null,30);
  const report=service.detail('a');
  assert.equal(report.status,'failed');
  assert.equal(report.inventoryReceived,10);
  assert.deepEqual(service.applicationHosts(hosts,report.applications[0]).map(h=>[h.id,h.versions]),[['a',['1.0']],['b',['2.0']]]);
  assert.equal(service.detail('b').findings,undefined);
  collect('a',[],40);
  assert.deepEqual(service.applicationHosts(hosts,report.applications[0]).map(h=>h.id),['b']);
  db.close();
});

test('legacy user and portable entries are discarded at ingestion',()=>{
  const db=new DatabaseSync(':memory:');
  const service=vulnerabilities(db,true);
  const hosts=['a','b'].map(id=>({id,name:id,os:'Windows'}));
  for (const {id:host} of hosts) {
    service.contact(host,true,10);
    service.configure(host,{action:'scan'},10);
    const {id}=service.claim(host,10);
    const apps=host==='a'?[['Vendor','Editor','1']]:[];
    const localApps=[['Vendor','Editor','2','user'],['','Editor.exe','','portable']];
    const evidence=decodeWindowsEvidence({platform:'windows',build:'123.1',product:'Pro',apps,localApps});
    service.save(host,{id,report:windowsInventory(evidence)},11);
  }
  const report=service.detail('a');
  assert.equal(report.localApplications,undefined);
  assert.deepEqual(service.applicationHosts(hosts,report.applications[0]).map(h=>[h.id,h.versions]),[['a',['1']]]);
  assert.equal(decodeWindowsEvidence({platform:'windows',build:'1',product:'Pro',apps:[],localApps:[]}).localApps,undefined);
  db.close();
});
