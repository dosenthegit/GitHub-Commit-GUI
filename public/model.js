export const oses = ['Linux', 'Windows'];
export const states = ['Planned', 'Started', 'Installed', 'Verified', 'Failed', 'Action required'];
export const agents = ['Reporting', 'Missing agent', 'Not reporting', 'Unknown'];
export const errors = ['Network', 'Permissions', 'Installation', 'Dependency', 'Restart', 'Other'];
const legacyLabels = {
  Planerat:'Planned', Påbörjat:'Started', Installerat:'Installed', Verifierat:'Verified', Misslyckat:'Failed',
  'Kräver åtgärd':'Action required', Rapporterar:'Reporting', 'Rapporterar inte':'Not reporting',
  'Saknar agent':'Missing agent', Okänt:'Unknown', Nätverk:'Network', Behörighet:'Permissions',
  Beroende:'Dependency', Omstart:'Restart', Annat:'Other'
};
const migrateLabel = label => Object.hasOwn(legacyLabels,label) ? legacyLabels[label] : label;
const translateRecord = record => ({ ...record,
  ...Object.fromEntries(['state','agent','errorType'].filter(key=>Object.hasOwn(record,key)).map(key=>[key,migrateLabel(record[key])]))
});
export function normalizeWorkspace(workspace) {
  return {...workspace,hosts:workspace.hosts.map(translateRecord),runs:workspace.runs.map(run=>({
    ...run,results:Object.fromEntries(Object.entries(run.results??{}).map(([id,result])=>[id,translateRecord(result)]))
  }))};
}

export const guide = [
  { title: 'Preparation', icon: 'clipboard', note: 'Inventory your hosts and check access to Patchplan.', tasks: ['Confirm access to the Patchplan web interface and HTTPS agent endpoint.', 'Import hosts and group them by operating system, site and environment.', 'Check DNS, TLS, network access and installation permissions.'] },
  { title: 'Pilot', icon: 'flask', note: 'Confirm agent reporting and test patching on representative hosts.', tasks: ['Select pilot hosts for Linux and Windows.', 'Register an agent for each host and confirm initial contact.', 'Document a pilot patch job and verify its results.'] },
  { title: 'Broad rollout', icon: 'layers', note: 'Plan rollout waves by environment and document results for each host.', tasks: ['Set maintenance windows, dependencies and rollback plans.', 'Install agents and schedule patching by host group.', 'Record results for each host and follow up on failed installations.'] },
  { title: 'Post-rollout verification', icon: 'shield', note: 'Confirm coverage and address remaining issues.', tasks: ['Check that all expected agents are reporting.', 'Verify installations, restarts and service health.', 'Document remaining actions and evidence from the latest run.'] }
];

export const isDemoMode = () => (localStorage.getItem('patchplan-mode') ?? localStorage.getItem('patchmon-mode')) === 'demo';
export const empty = () => ({ hosts: [], runs: [], history: [], guide: [], threshold: 48 });
export const keyFor = h => [h.site, h.env, h.name].map(v => v.toLowerCase()).join('\n');
export function id() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, value => value.toString(16).padStart(2, '0')).join('');
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
}
export const recordedAgent = h => {
  if (h.agent !== 'Reporting') return h.agent;
  return h.report ? h.agent : 'Unknown';
};
export function agentStatus(h, threshold, now = Date.now()) {
  const agent = recordedAgent(h);
  return agent === 'Reporting' && now - Date.parse(h.report) > threshold * 3600000 ? 'Not reporting' : agent;
}
export function nextStep(h, agent) {
  if (h.next) return h.next;
  if (h.state === 'Failed' || h.state === 'Action required') return 'Troubleshoot and follow up';
  if (agent === 'Missing agent') return 'Plan agent installation';
  if (agent === 'Not reporting') return 'Check agent contact';
  if (agent === 'Unknown') return 'Confirm agent status';
  if (h.state === 'Installed') return 'Verify installation';
  if (h.state === 'Started') return 'Record results';
  return h.state === 'Verified' ? 'Follow up on reporting' : 'Schedule installation';
}
export const isDone = h => h.state === 'Verified' && h.verified && h.evidence;
export const outcome = (r, host) => r.results[host] ?? { state:'Planned' };

export function runnerContact(runners, threshold, now = Date.now()) {
  if (!runners) return { status:'Unknown', lastSeen:0 };
  if (!runners.length) return { status:'Missing agent', lastSeen:0 };
  const lastSeen = Math.max(0, ...runners.map(runner => runner.last_seen || 0));
  const status = !lastSeen ? 'Unknown' : now - lastSeen > threshold * 3600000 ? 'Not reporting' : 'Reporting';
  return { status, lastSeen };
}

export const guideTaskKey = (phase, task) => phase === 0 && task === 0 ? '0-0-patchplan' : phase+'-'+task;

function parseRows(input, separator) {
  const rows = [];
  let row = [], field = '', quoted = false;
  for (let i = 0; i < input.length; i++) {
    const char = input[i];
    if (quoted) {
      if (char === '"' && input[i + 1] === '"') { field += '"'; i++; }
      else if (char === '"') quoted = false;
      else field += char;
    } else if (char === '"' && field === '') quoted = true;
    else if (char === separator) { row.push(field.trim()); field = ''; }
    else if (char === '\n' || char === '\r') {
      if (char === '\r' && input[i + 1] === '\n') i++;
      row.push(field.trim());
      if (row.some(Boolean)) rows.push(row);
      row = [];
      field = '';
    } else field += char;
  }
  if (quoted) throw new Error('The CSV contains an unterminated quoted field.');
  row.push(field.trim());
  if (row.some(Boolean)) rows.push(row);
  return rows;
}

export function importCsv(input) {
  input = input.replace(/^\uFEFF/, '');
  const separator = input.split(/\r?\n/, 1)[0].includes(';') ? ';' : ',';
  const [header, ...rows] = parseRows(input, separator);
  if (!header || !rows.length) throw new Error('The CSV contains no host rows.');
  const aliases = { miljö:'environment',grupp:'group',osversion:'os version',agentstatus:'agent status',
    'senaste rapport':'last report','nästa åtgärd':'next action',anteckning:'note' };
  const columns = header.map(v => {const key=v.toLowerCase();return Object.hasOwn(aliases,key)?aliases[key]:key;});
  if (['hostname','os','site','environment','group'].some(v => !columns.includes(v))) {
    throw new Error('The CSV must include hostname, os, site, environment and group.');
  }
  return rows.map((row, i) => {
    const get = (...names) => names.map(name => row[columns.indexOf(name)]).find(Boolean) ?? '';
    const name = get('hostname'), os = oses.find(v => v.toLowerCase() === get('os').toLowerCase());
    const site = get('site'), env = get('environment'), group = get('group');
    if (!name || !os || !site || !env || !group) throw new Error('Check hostname, Linux or Windows, site, environment and group on data row ' + (i + 1) + '.');
    const agent = migrateLabel(get('agent status')) || 'Unknown', report = get('last report');
    if (!agents.includes(agent) || (report && (!Number.isFinite(Date.parse(report)) || Date.parse(report) > Date.now())) || (agent === 'Reporting' && !report)) {
      throw new Error('Check agent status and report time on data row ' + (i + 1) + '.');
    }
    return { id: id(), name, os, osVersion: get('os version'), site, env, group, state:'Planned', agent,
      report: report ? new Date(report).toISOString() : '', next:get('next action'), errorType:'', error:'',
      verified:'', evidence:'', note: get('note') };
  });
}
export function csvCell(value) {
  const text = String(value ?? '');
  const safe = /^[=+\-@\t\r]/.test(text.trimStart()) || /^[\t\r]/.test(text) ? "'" + text : text;
  return '"' + safe.replaceAll('"', '""') + '"';
}

export function example() {
  const hoursAgo = n => new Date(Date.now() - n * 3600000).toISOString();
  const first = [
    ['lnx-web-01','Linux','Ubuntu 24.04','Datacenter A','Production','Web','Verified','Reporting'],
    ['win-app-02','Windows','Server 2022','Datacenter A','Production','Application','Verified','Reporting'],
    ['lnx-db-03','Linux','Rocky Linux 9','Datacenter B','Production','Database','Installed','Reporting'],
    ['win-file-01','Windows','Server 2022','Datacenter B','Production','File server','Failed','Missing agent'],
    ['lnx-proxy-02','Linux','Debian 12','Datacenter B','DMZ','Proxy','Action required','Reporting'],
    ['win-test-04','Windows','Server 2025','Datacenter A','Test','Application','Planned','Missing agent']
  ];
  const distribution = [['Verified','Reporting',11],['Installed','Reporting',2],['Started','Reporting',1],['Planned','Missing agent',2],['Action required','Reporting',1],['Failed','Missing agent',1]];
  const rows = [...first];
  distribution.forEach(([state, agent, count]) => {
    for(let i=0;i<count;i++) {
      const n = rows.length + 1, linux = n % 3 !== 2;
      rows.push([(linux?'lnx':'win') + '-srv-' + String(n).padStart(2,'0'), linux?'Linux':'Windows', linux?(n%5===0?'Debian 12':'Ubuntu 24.04'):(n%4===0?'Server 2025':'Server 2022'),
        n % 2 ? 'Datacenter A' : 'Datacenter B', n % 4 ? 'Production' : 'Test', n % 3 ? 'Application' : 'Infrastructure', state, agent]);
    }
  });
  const result = empty();
  result.hosts = rows.map(([name,os,osVersion,site,env,group,state,agent],i) => ({
    id: 'h'+i, name, os, osVersion, site, env, group, state, agent,
    report: agent === 'Reporting' ? hoursAgo(i === 4 || i === 22 ? 72 : 1 + i % 4) : '',
    verified: state === 'Verified' ? hoursAgo(4+i) : '',
    evidence: state === 'Verified' ? 'Example: agent report and service health check.' : '',
    errorType: state === 'Failed' ? 'Permissions' : state === 'Action required' ? 'Network' : '',
    error: state === 'Failed' ? 'The installation account lacks local administrative permissions.' : state === 'Action required' ? 'No agent report within 48 hours.' : '',
    next: i === 3 ? 'Check the installation account' : i === 4 ? 'Check the network route to Patchplan' : '',
    note: ''
  }));
  result.guide = ['0-0-patchplan','0-1','0-2','1-0','1-1','1-2','2-0'];
  const run = (id, name, scope, targets, planned, results, dependency = '') => ({id, name, scope, targets, planned, results, dependency, note:''});
  const verified = (items,hours) => ({state:'Verified', packages:items, date:hoursAgo(hours), evidence:'Example: version check and service test.',errorType:'',error:''});
  result.runs = [
    run('r1','Pilot · Linux web','Single host',['h0'],'openssl; curl',{'h0':verified('openssl\ncurl',26)}),
    run('r2','Wave 1 · Production','Multiple hosts',['h0','h1','h2'],'openssl; Windows cumulative update',
      {'h0':verified('openssl',4),'h1':verified('Windows cumulative update',5),'h2':{state:'Installed',packages:'openssl',date:hoursAgo(3)}}, 'r1'),
    run('r3','Wave 2 · DMZ','Multiple hosts',['h4','h11'],'Proxy and security updates',{},'r2')
  ];
  result.history = [
    { time:hoursAgo(3), title:'Host updated', detail:'lnx-db-03 · Installed' },
    { time:hoursAgo(4), title:'Run result verified', detail:'Wave 1 · Production · lnx-web-01' },
    { time:hoursAgo(5), title:'Agent installation failed', detail:'win-file-01 · Permissions' },
    { time:hoursAgo(26), title:'Pilot verified', detail:'Pilot · Linux web' }
  ];
  return result;
}
