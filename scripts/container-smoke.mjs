import assert from 'node:assert/strict';

const base = 'http://127.0.0.1:3000';
const unauthenticated = (path,options) => fetch(base+path,{...options,redirect:'manual',signal:AbortSignal.timeout(6000)});
let cookie;
const fetchLocal = (path,options={}) => unauthenticated(path,{...options,headers:{Cookie:cookie,...options.headers}});
async function json(path) {
  const res = await fetchLocal(path);
  assert.equal(res.status,200,path);
  return res.json();
}

assert.equal(process.getuid(),1000,'The container must run as the unprivileged Node user');
assert.equal((await unauthenticated('/healthz')).status,204);
assert.equal((await unauthenticated('/')).headers.get('location'),'/login?next=%2F');
const loginPage = await unauthenticated('/login');
assert.match(await loginPage.text(),/Sign in/);
assert.equal(loginPage.headers.get('referrer-policy'),'same-origin',
  'Browser form submission must include the same-origin Origin header');
for (const path of ['/api/workspace','/api/demo/overview','/api/schedule/agent-bootstrap/Get-PatchplanAgent.sh']) {
  assert.equal((await unauthenticated(path)).status,401);
}
const signIn = (origin,password,next) => unauthenticated('/login',{method:'POST',headers:{Origin:origin},
  body:new URLSearchParams({username:'admin',password,next})});
assert.equal((await signIn('https://invalid.example','incorrect','/')).status,403);
assert.equal((await signIn(base,'incorrect','/')).status,401);
const login = await signIn(base,process.env.PATCHPLAN_HOME_PASSWORD,'/ignored/%2e%2e//invalid.example');
assert.equal(login.status,303);
assert.equal(login.headers.get('location'),'/');
const session = login.headers.get('set-cookie');
assert.match(session,/HttpOnly; SameSite=Strict/);
cookie = session.split(';')[0];
assert.match(await (await fetchLocal('/')).text(),/<body data-home-sign-in/);
const security = await json('/api/security');
assert.equal(security.mode,'home');
assert.equal(security.enterprise,false);
assert.equal(security.role,'admin');
assert.deepEqual(await json('/api/schedule/rollout'),{statuses:[],rebootRequired:[]});
const bootstrap = await fetchLocal('/api/schedule/agent-bootstrap/Get-PatchplanAgent.sh');
assert.equal(bootstrap.status,200);
assert.equal(bootstrap.headers.get('content-disposition'),'attachment; filename="Get-PatchplanAgent.sh"');
const linuxScript = await bootstrap.text();
assert.match(linuxScript,/\/api\/runner\/download/);
assert.equal(await (await fetchLocal('/api/schedule/agent-bootstrap?channel=linux')).text(),linuxScript);
assert.equal((await fetchLocal('/api/runner/download',{method:'POST'})).status,403);
assert.equal((await json('/api/demo/overview')).stats.total,24);
const inventory = await json('/api/demo/inventory');
assert.equal(inventory.hosts.length,24);
assert.equal((await json('/api/demo/reports')).hostCount,24);
assert.ok((await json('/api/demo/patches')).rows.some(row=>row.channel==='windows-update'));
const vulnerabilities = await fetchLocal('/vulnerabilities');
assert.equal(vulnerabilities.status,200);
assert.match(await vulnerabilities.text(),/central Trivy scans of Linux hosts/);
assert.match(await (await fetchLocal('/vulnerabilities.js')).text(),/Schedule scan/);
assert.deepEqual((await json('/api/schedule/vulnerabilities')).hosts,[]);
assert.equal((await unauthenticated('/api/schedule/vulnerabilities')).status,401);
const sampleRuns=await json('/api/demo/schedules');
assert.ok(sampleRuns.runs.length>0);
assert.equal((await json('/api/schedule')).runs.length,0);
assert.ok((await json('/api/demo/schedules/result?id='+sampleRuns.runs[0].id)).rows.length);
assert.equal((await fetchLocal('/api/demo/schedules',{method:'POST'})).status,405);
async function checkPdf(path) {
  const pdf = await fetchLocal(path);
  assert.equal(pdf.status,200,path);
  assert.match(pdf.headers.get('content-type'),/^application\/pdf$/);
  assert.equal(Buffer.from(await pdf.arrayBuffer()).subarray(0,5).toString(),'%PDF-');
}
for (const kind of ['patch','vulnerabilities','winget']) {
  await checkPdf('/api/demo/reports/pdf?kind='+kind);
}
assert.equal((await fetchLocal('/api/demo/reports/pdf',{method:'POST'})).status,405);
assert.equal((await unauthenticated('/api/runner/poll',{method:'POST'})).status,401);
assert.equal((await fetchLocal('/api/workspace',{
  method:'PUT',headers:{'Content-Type':'application/json',Origin:'https://example.invalid'},body:'{}'
})).status,403);
const data={hosts:[],guide:[],runs:[],history:[]};
assert.equal((await fetchLocal('/api/workspace',{
  method:'PUT',headers:{'Content-Type':'application/json',Origin:base},body:JSON.stringify({revision:0,data})
})).status,200);
assert.deepEqual((await json('/api/workspace')).data,data);
const reportPost=(path,payload)=>fetchLocal('/api/reports'+path,{method:'POST',
  headers:{Origin:base,'Content-Type':'application/json'},body:JSON.stringify(payload)});
const definition={name:'Local test',days:7,recipients:['ops@example.invalid']};
const created=await reportPost('',definition);
assert.equal(created.status,200);
const {id}=await created.json();
const listing=await json('/api/reports');
assert.equal(listing.canManage,true);
const {revision}=listing.definitions.find(item=>item.id===id);
assert.equal((await reportPost('',{...definition,id,revision,recipients:['other@example.invalid']})).status,200);
assert.equal((await reportPost('/send',{id,revision})).status,409);
assert.equal((await json('/api/reports')).deliveries.length,0);
for (const kind of ['vulnerabilities','winget']) {
  const saved = await reportPost('',{...definition,kind});
  assert.equal(saved.status,200);
  const {id} = await saved.json();
  const report = (await json('/api/reports')).definitions.find(item=>item.id===id);
  assert.equal(report.kind,kind);
  if (kind==='winget') assert.equal(report.scope.os,'Windows');
  await checkPdf('/api/reports/pdf?id='+id);
}
const logout=await fetchLocal('/logout',{method:'POST',headers:{Origin:base}});
assert.equal(logout.status,303);
assert.equal((await fetchLocal('/api/workspace')).status,401);
console.log('Home login, logout, SQLite writes, demo reports and request isolation passed.');
