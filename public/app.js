import { timeZone } from '/workspace-timezone.js';
import { canRefreshInBackground, startAutoRefresh } from './auto-refresh.js';
import { oses, states, agents, errors, guide, empty, keyFor, id, agentStatus, nextStep, outcome, runnerContact, guideTaskKey, importCsv, csvCell, example, normalizeWorkspace, isDemoMode } from './model.js';

const paths = {
  grid:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  server:'M4 3h16a1 1 0 0 1 1 1v5H3V4a1 1 0 0 1 1-1z M3 9v5h18V9 M3 14v5a1 1 0 0 0 1 1h16a1 1 0 0 0 1-1v-5 M6 6h1 M6 12h1 M6 17h1 M11 6h6 M11 12h6 M11 17h6',
  activity:'M2 12h5l3-7 4 14 3-7h5',
  layers:'M12 3 2 8l10 5 10-5-10-5z M2 12l10 5 10-5 M2 16l10 5 10-5',
  alert:'M10.3 4a2 2 0 0 1 3.4 0L22 18a2 2 0 0 1-1.6 3H3.6A2 2 0 0 1 2 18L10.3 4z M12 9v4 M12 17h.01',
  clipboard:'M9 5H5v16h14V5h-4 M9 3h6v4H9z M8 12h8 M8 16h6',
  history:'M3 12a9 9 0 1 1 2.8 6.5 M3 5v7h7 M12 7v5l3 2',
  plus:'M12 5v14 M5 12h14', search:'M18 18l4 4 M20 11a9 9 0 1 1-18 0 9 9 0 0 1 18 0z',
  check:'m5 12 4 4L19 6', clock:'M12 7v5l3 2 M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0z',
  shield:'M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11z M9 12l2 2 4-4',
  flask:'M9 3h6 M10 3v6L4 19a1 1 0 0 0 1 2h14a1 1 0 0 0 1-2L14 9V3 M7 15h10',
  chevron:'m9 6 6 6-6 6', down:'m6 9 6 6 6-6', close:'M6 6l12 12 M18 6 6 18',
  upload:'M4 16v4h16v-4 M12 16V4 M7 9l5-5 5 5', download:'M4 16v4h16v-4 M12 4v12 M7 11l5 5 5-5',
  filter:'M4 6h16 M7 12h10 M10 18h4', linux:'M4 5h16v14H4z M8 9l3 3-3 3 M13 15h3',
  windows:'M3 5l8-1v8H3z M13 4l8-1v9h-8z M3 14h8v8l-8-1z M13 14h8v9l-8-1z',
  menu:'M4 6h16 M4 12h16 M4 18h16', info:'M12 11v6 M12 7h.01 M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0z',
  box:'M12 3 3 7v10l9 4 9-4V7z M3 7l9 4 9-4 M12 11v10 M7 5l10 4'
};
const icon = (name, size = 20) => '<svg aria-hidden="true" width="'+size+'" height="'+size+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[name]+'"/></svg>';
const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const $ = selector => document.querySelector(selector);
const dateFormat = new Intl.DateTimeFormat('en-GB', { dateStyle:'short', timeStyle:'short', timeZone });
const fmt = value => value ? dateFormat.format(new Date(value)) : '—';
function localTime(value) {
  if (!value) return '';
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '';
  return new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,16);
}
const readTime = value => value ? new Date(value).toISOString() : '';
const tones = {
  Planned:'neutral', Started:'blue', Installed:'blue', Verified:'green', Failed:'red', 'Action required':'amber', 'Verification pending':'amber',
  'Awaiting first contact':'blue', 'Awaiting inventory':'amber', 'Maintenance in progress':'blue',
  'Restart required':'amber', 'Channel needs attention':'amber', Reporting:'green', 'Missing agent':'amber', 'Not reporting':'red', Unknown:'neutral'
};
const tag = (label, tone = tones[label] ?? 'neutral') => '<span class="tag '+tone+'"><i></i>'+esc(label)+'</span>';
const btn = (label, action, glyph, kind = '') => '<button type="button" class="button '+kind+'" data-action="'+action+'">'+(glyph ? icon(glyph,17) : '')+esc(label)+'</button>';
const navigation = [
  ['Overview','overview','grid'],['Host inventory','hosts','server'],['Agent status','agents','activity'],
  ['Rollout Status','guide','clipboard'],['Change history','history','history']
];
const views = new Set(navigation.map(([, route]) => route));
const currentRoute = () => {
  const route = location.hash.slice(1);
  return route === 'issues' ? 'agents' : views.has(route) ? route : 'overview';
};
let view = currentRoute();
let demo = isDemoMode();
let exampleData = example(), liveData = empty(), revision = 0, liveReady = false, loadError = '', busy = false;
const sampleHostIds = new Set(exampleData.hosts.map(host=>host.id));
let filters = {}, hostPage = 1, groupBy = '', searchQuery = '', historyPage = 1;
let toastTimer;
const data = () => demo ? exampleData : liveData;
const dashboards = { live:{}, demo:{} };
const currentDashboard = () => dashboards[demo?'demo':'live'];
let rolloutCheckedAt = 0, rolloutError = false;
let hostRemovals = [], rebootRequired = new Set(), liveRollout = new Map();
let securityInfo;
let agentAutoUpdate = false;
let contactCheckedAt = 0, rolloutFilter = '';
let agentTargetRelease;
let agentContacts = null, contactLoad = null, contactError = '';
const channelName = { linux:'Linux', 'windows-update':'Windows Update', winget:'WinGet', trivy:'Trivy' };
const agentViewStates = [...agents.slice(0,3), 'Awaiting first contact', 'Channel needs attention', 'Unknown'];
function contact(h) {
  if (demo) return { status:agentStatus(h, data().threshold), lastSeen:Date.parse(h.report) || 0 };
  const runners=agentContacts?.get(h.id);
  if (!runners?.length) return runnerContact(agentContacts ? [] : null,data().threshold);
  const required=h.os==='Windows'?'windows-update':'linux';
  const expected=[...new Set([required,...runners.map(row=>row.channel)])];
  const states=expected.map(channel=>channelContact(runners.find(row=>row.channel===channel)));
  const lastSeen=Math.max(...states.map(state=>state.lastSeen));
  if (states.every(state=>state.status==='Reporting')) return {status:'Reporting',lastSeen};
  if (states.every(state=>state.status===states[0].status)) return {status:states[0].status,lastSeen};
  return {status:'Channel needs attention',lastSeen};
}
function channelContact(runner) {
  if (runner && !runner.last_seen) return {status:'Awaiting first contact',lastSeen:0};
  return runnerContact(agentContacts ? (runner ? [runner] : []) : null,data().threshold);
}
function refreshContacts(background = false) {
  if (contactLoad) return contactLoad;
  contactLoad = (async () => {
    try {
      const response = await fetch(demo?'/api/demo/agents':'/api/schedule/agents');
      if (!response.ok) throw new Error('Could not load agent contact information.');
      const { runners, agentsAutoUpdate, agentRelease } = await response.json();
      agentAutoUpdate = agentsAutoUpdate;
      agentTargetRelease = agentRelease;
      const indexed = new Map();
      for (const runner of runners) {
        if (!indexed.has(runner.host)) indexed.set(runner.host, []);
        indexed.get(runner.host).push(runner);
      }
      agentContacts = indexed; contactCheckedAt = Date.now();
      contactError = '';
    } catch (error) {
      contactError = 'Agent contact could not be refreshed.'+(contactCheckedAt?' Last successful refresh '+fmt(contactCheckedAt)+'.':'');
    } finally { contactLoad = null; }
  })();
  return contactLoad;
}

async function updateContacts() {
  await refreshContacts();
  if (view === 'agents') render();
}

function notify(message) {
  $('#toast').textContent = message;
  $('#toast').classList.add('visible');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $('#toast').classList.remove('visible'), 6000);
}

async function refreshSecurity() {
  try {
    const response=await fetch('/api/security');
    securityInfo=response.ok ? await response.json() : undefined;
  } catch { securityInfo=undefined; }
}

async function refreshRemovals() {
  const response = await fetch('/api/schedule/host-removal');
  if (response.ok) hostRemovals = (await response.json()).removals;
}
async function refreshRollout() {
  try {
    const response = await fetch('/api/schedule/rollout');
    if (response.ok) {
      const result = await response.json();
      rebootRequired = new Set(result.rebootRequired);
      liveRollout = new Map(result.statuses.map(status=>[status.host,status]));
      rolloutCheckedAt = Date.now();
      rolloutError = false;
    } else rolloutError = true;
  } catch { rolloutError = true; }
}
async function load() {
  if (demo) { if (view === 'overview') await refreshDashboard(); if(view==='agents') await refreshContacts(); return; }
  try {
    const response = await fetch('/api/workspace');
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.message);
    revision = payload.revision;
    liveData = normalizeWorkspace(payload.data ?? empty());
    liveReady = true;
    loadError = '';
  } catch (error) {
    loadError = error.message || 'The database is unavailable.';
  }
  if (!demo && liveReady) await Promise.all([refreshSecurity(),refreshRemovals().catch(()=>{})]);
  if (!demo && liveReady && view === 'agents') await refreshContacts();
  if (!demo && liveReady && view === 'hosts') await refreshRollout();
  if (!demo && liveReady && view === 'guide') await Promise.all([refreshRollout(),refreshContacts()]);
  render();
  if (!demo && liveReady && view === 'overview') await refreshDashboard();
}

async function commit(change, event) {
  if (busy) throw new Error('An update is already being saved.');
  if (!demo && !liveReady) throw new Error('Load the workspace before saving.');
  const draft = structuredClone(data());
  change(draft);
  if (event) draft.history.unshift({ time:new Date().toISOString(), ...event });
  if (demo) {
    exampleData = draft;
    return;
  }
  busy = true;
  try {
    const response = await fetch('/api/workspace', { method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({revision, data:draft}) });
    const result = await response.json();
    if (!response.ok) throw new Error(result.message || 'Could not save your changes.');
    liveData = draft;
    revision = result.revision;
  } finally { busy = false; }
}

const field = (label, control, full = false) => '<label class="field'+(full?' full':'')+'"><span>'+esc(label)+'</span>'+control+'</label>';
const input = (name, value = '', options = '') => '<input name="'+name+'" value="'+esc(value)+'" '+options+'>';
const area = (name, value = '', options = '') => '<textarea name="'+name+'" rows="3" '+options+'>'+esc(value)+'</textarea>';
const option = (label, value, current) => '<option value="'+esc(value)+'"'+(value===current?' selected':'')+'>'+esc(label)+'</option>';
const select = (name, options, val, attrs = '') => '<select name="'+name+'" '+attrs+'>'+options.map(v => Array.isArray(v)?option(v[0],v[1],val):option(v,v,val)).join('')+'</select>';
const values = (items, key) => [...new Set(items.map(item => item[key]).filter(Boolean))].sort((a,b) => a.localeCompare(b,'en'));
const emptyState = (glyph, title, note, action = '') => '<div class="empty">'+icon(glyph,26)+'<strong>'+esc(title)+'</strong><p>'+esc(note)+'</p>'+action+'</div>';
const panelTitle = (title, text = '', action = '') => '<div class="panel-head"><div><h2>'+esc(title)+'</h2>'+(text?'<p>'+esc(text)+'</p>':'')+'</div>'+action+'</div>';
function go(route, preset = {}) {
  view = route;
  filters = preset;
  hostPage = 1;
  searchQuery = '';
  groupBy = '';
  historyPage = 1;
  document.body.classList.remove('menu-open');
  if (location.hash !== '#'+route) history.pushState(null,'','#'+route);
  render();
  window.scrollTo(0,0);
  if ((demo || liveReady) && route === 'agents') updateContacts();
  if (!demo && liveReady && route === 'hosts') {
    refreshRollout().then(()=>{ if (!demo && view === 'hosts') updateHostResults(); });
  }
  if (!demo && liveReady && route === 'guide') refreshRolloutView();
  if ((demo || liveReady) && route === 'overview') refreshDashboard();
}
function header(title, text, actions = '') {
  return '<div class="page-head"><div><h1>'+esc(title)+'</h1><p>'+esc(text)+'</p></div><div class="actions">'+actions+'</div></div>';
}
function renderNav() {
  const links = ([label, route, glyph]) => '<a href="#'+route+'" data-nav="'+route+'" '+(view===route?'class="active" aria-current="page"':'')+'>'+icon(glyph,19)+esc(label)+'</a>';
  $('#sidebar').innerHTML = '<a class="brand" href="#overview" data-nav="overview"><span class="brand-icon">'+icon('layers',24)+'</span><span><b>Patchplan</b><small>Patch management</small></span></a>'+
    '<nav><div class="nav-caption">WORKSPACE</div>'+navigation.slice(0,3).map(links).join('')+
    '<a href="/patches">'+icon('box',19)+'Patch management</a>'+
    '<a href="/schedules">'+icon('clock',19)+'Scheduling</a>'+
    '<a href="/package-inventory">'+icon('box',19)+'Package inventory</a>'+
    '<a href="/vulnerabilities">'+icon('shield',19)+'Vulnerabilities</a>'+
    '<div class="nav-caption lower">ADMINISTRATION</div>'+links(navigation[3])+'<a href="/reports">'+icon('clipboard',19)+'Reports</a>'+links(navigation[4])+'</nav>'+
    '<div class="sidebar-foot"><div class="side-mode"><span class="side-mode-icon">'+icon(demo?'flask':'shield',17)+'</span><div><strong>'+ (demo?'Demo mode':securityInfo?.mode==='home'?'Home mode':'Live inventory')+'</strong><small>'+(demo?'Sample hosts':securityInfo?.version?esc('v'+securityInfo.version+' · '+securityInfo.role):'Saved workspace')+'</small></div></div>'+
    '<button type="button" class="mode-btn" data-action="mode">'+(demo?'Open live workspace':'Show sample data')+'</button></div>';
  $('#topbar').innerHTML = '<div class="crumb"><button class="icon-btn menu-toggle" data-menu-toggle aria-controls="sidebar" aria-expanded="false" aria-label="Menu">'+icon('menu')+'</button><span>Patchplan</span>'+icon('chevron',14)+'<b>'+navigation.find(([,route])=>route===view)[0]+'</b></div><div class="top-options"><span class="context"><i></i>'+ (demo?'Sample data':liveReady?'Live workspace':'Loading workspace')+'</span><button type="button" class="button theme-button" data-theme-toggle>Dark mode</button></div>';
  window.patchplanTheme?.sync();
}
function render() {
  renderNav();
  const target = $('#content');
  if (!demo && !liveReady) {
    target.innerHTML = header('Live workspace', 'Inventory and documentation for your patch rollout.')+
      '<section class="panel">'+emptyState(loadError?'alert':'clock',loadError?'Could not load the workspace':'Loading workspace',loadError,loadError?btn('Try again','reload','history','primary'):'')+'</section>';
    return;
  }
  const renderer = { overview, hosts:inventory, agents:agentView, guide:guideView, history:historyView };
  target.innerHTML = renderer[view]();
}

function metrics(items) {
  return '<div class="metrics">'+items.map(([label, count, detail, glyph, tone, action]) =>
    '<'+(action?'button type="button" data-action="'+action+'"':'div')+' class="metric">'+
      '<span class="metric-icon '+tone+'">'+icon(glyph,21)+'</span><span class="metric-body"><span class="metric-label">'+esc(label)+'</span><strong>'+count+'</strong><small>'+esc(detail)+'</small></span>'+
      (action?'<span class="metric-go">'+icon('chevron',16)+'</span>':'')+'</'+(action?'button':'div')+'>').join('')+'</div>';
}

function refreshDashboard(background = false) {
  const state = currentDashboard();
  if (state.loading) return state.loading;
  state.loading = (async () => {
    try {
      const response = await fetch(demo?'/api/demo/overview':'/api/schedule/overview');
      if (!response.ok) throw new Error();
      state.data = await response.json();
      state.error = '';
    } catch {
      if (background) return;
      state.error = 'Could not refresh the patch overview.';
    } finally { state.loading = null; }
    if (view === 'overview' && currentDashboard() === state) {
      if (!background) render();
      else if (canRefreshInBackground()) $('#content').innerHTML = overview();
    }
  })();
  return state.loading;
}

function overview() {
  const {data:dashboard,error:dashboardError}=currentDashboard();
  const title = header('Overview','Host counts, patch status and operating system distribution.',btn('Refresh','refresh-dashboard','history'));
  const message = (demo ? '<p class="scheduler-message">Demo mode · Sample patch status and OS versions.</p>' : '')+
    (dashboardError ? '<p class="scheduler-message" role="status">'+esc(dashboardError)+'</p>' : '');
  if (!dashboard) return title+message+'<section class="panel">'+emptyState(dashboardError?'alert':'clock',
    dashboardError?'Patch status is unavailable':'Loading patch status','')+'</section>';
  const {stats,systems,serverTime} = dashboard;
  const number = new Intl.NumberFormat('en-GB');
  const percent = new Intl.NumberFormat('en-GB',{style:'percent',maximumFractionDigits:1});
  const portion = count => stats.total ? count/stats.total : 0;
  const patchLevels = [
    ['Updates reported',stats.pending,'amber'],
    ['No updates reported',stats.clear,'green'],
    ['Inventory needs attention',stats.incomplete,'amber']
  ];
  const distribution = systems.map(system=>'<tr class="os-family"><th scope="row">'+esc(system.os)+'</th><td>'+number.format(system.total)+'</td><td>'+
    '<div class="os-share"><span>'+percent.format(portion(system.total))+'</span><div class="os-track" aria-hidden="true"><div style="width:'+100*portion(system.total)+'%"></div></div></div></td></tr>'+
    system.versions.map(row=>'<tr><th scope="row" class="os-version">'+esc(row.name===system.os ? row.version :
      row.name+(row.version==='Unknown version'||row.name.includes(row.version)?'':' · '+row.version))+'</th><td>'+number.format(row.count)+'</td>'+
      '<td>'+percent.format(portion(row.count))+'</td></tr>').join('')).join('');
  return title+message+metrics([
    ['Total hosts',number.format(stats.total),'Registered in host inventory','server','blue','all-hosts'],
    ...patchLevels.map(([label,count,tone],i)=>[label,number.format(count),
      [number.format(stats.offers)+' update offers across hosts'+(stats.awaitingScan?' · '+number.format(stats.awaitingScan)+' awaiting a new scan':''),'Current scans show no updates','Missing, failed, stale or incomplete scans'][i],
      ['box','shield','info'][i],tone,['open-patches','','hosts-with-incomplete-inventory'][i]])
  ])+'<p class="muted">Scans are current for 12 hours. All registered update channels must report before a host can be marked clear.'+
    (serverTime?' Last refreshed '+fmt(serverTime)+'.':'')+'</p><section class="panel space-top">'+panelTitle('Operating systems and versions','Shows the reported OS when available and the recorded OS otherwise.')+
    (distribution?'<div class="table-wrap"><table class="os-table"><thead><tr><th scope="col">Operating system / version</th><th scope="col">Hosts</th><th scope="col">Share of all hosts</th></tr></thead><tbody>'+distribution+'</tbody></table></div>':
    emptyState('server','No registered hosts',''))+'</section>';
}

function rolloutFor(host) {
  if (demo) return host;
  return liveRollout.get(host.id) ?? {state:'Unknown',reason:'Automatic rollout status is unavailable.'};
}

function reportedOsVersion(host) {
  const snapshot = liveRollout.get(host.id);
  if (demo || snapshot?.os!==host.os) return '';
  const name = snapshot.reportedOsName?.trim();
  const version = snapshot.reportedOsVersion?.trim();
  if (!name) return version || '';
  if (!version || name.includes(version)) return name;
  return name+' '+version;
}
const displayedOsVersion = host => reportedOsVersion(host) || host.osVersion;

function getHosts() {
  const d = data(), query = searchQuery.trim().toLocaleLowerCase('en');
  return d.hosts.filter(h => {
    return (!query || [h.name,h.os,displayedOsVersion(h),h.site,h.env,h.group].some(value=>String(value??'').toLocaleLowerCase('en').includes(query))) &&
      (!filters.os || h.os===filters.os) && (!filters.site||h.site===filters.site) && (!filters.env||h.env===filters.env) &&
      (!filters.group||h.group===filters.group) && (!filters.agent||contact(h).status===filters.agent) &&
      (!filters.channel || (agentContacts?.get(h.id) ?? []).some(runner=>filters.channel==='trivy'?runner.trivyAvailable:runner.channel===filters.channel)) &&
      (!filters.errorType||h.errorType===filters.errorType) &&
      (!filters.state||(removalStatus(h)?'Removal pending':rolloutFor(h).state)===filters.state);
  });
}
function filterBar(items) {
  const fields = [['Operating system','os',oses],['Site','site',values(items,'site')],['Environment','env',values(items,'env')],['Host group','group',values(items,'group')],
    ...(view === 'agents' ? [['Agent status','agent',agentViewStates],['Channel','channel',Object.entries(channelName).map(([id,label])=>[label,id])]] : [['Error type','errorType',errors],['Rollout status','state',demo?states:[...states,'Awaiting first contact','Awaiting inventory','Maintenance in progress','Restart required','Verification pending','Removal pending','Unknown']]])];
  return '<div class="filter-bar"><label class="search">'+icon('search',17)+'<input type="search" id="host-search" placeholder="Search hosts…" aria-label="Search hosts" value="'+esc(searchQuery)+'"></label>'+
    '<div class="filter-controls">'+fields.map(([label,k,options])=>select('filter-'+k,[[label,''],...options],filters[k]??'','data-filter="'+k+'" aria-label="'+label+'"')).join('')+'</div>'+
    '<div class="filter-end">'+(view === 'hosts' ? select('group-by',[['Group by',''],['Operating system','os'],['Environment','env'],['Site','site'],['Host group','group']],groupBy,'id="group-by" aria-label="Group hosts"'):'')+
    (Object.values(filters).some(Boolean)||searchQuery?btn('Clear filters','clear-filters','close','subtle'):'')+'</div></div>';
}
function removalStatus(host) {
  const work = demo ? [] : hostRemovals.filter(row=>row.host===host.id);
  if (!work.length) return '';
  const labels={waiting:'Waiting for agent',upgrade:'Agent upgrade required',sent:'Awaiting confirmation',done:'Agent removed',failed:'Cleanup failed'};
  return tag('Removal pending','amber')+work.map(row=>'<small>'+esc(channelName[row.channel] || row.channel)+
    ' · '+esc(labels[row.state] || row.state)+(row.detail?' · '+esc(row.detail):'')+'</small>').join('');
}
function hostDeleteControl(host) {
  const role = securityInfo?.role;
  const reason = demo ? 'Open the live workspace to delete hosts.' :
    !role ? 'Could not verify access. Refresh Host inventory.' :
    role!=='admin' ? 'Administrator access is required.' : '';
  return '<span class="host-delete-control"><button type="button" class="button danger" data-action="remove-host:'+esc(host.id)+'"'+
    (reason?' disabled':'')+'>Delete host</button>'+(reason?'<small>'+esc(reason)+'</small>':'')+'</span>';
}
async function queueInventoryScanForm(host) {
  if (!host || demo || !['admin','operator'].includes(securityInfo?.role)) return;
  try {
    const response=await fetch('/api/schedule/inventory?host='+encodeURIComponent(host.id));
    const detail=await response.json();
    if (!response.ok) throw new Error(detail.message || 'Could not load registered agent channels.');
    const channels=detail.channels ?? [];
    if (!channels.length) {
      showDialog('Queue inventory scan · '+host.name,'A registered agent is required before Patchplan can request a scan.',
        '<p>No eligible agent channel is registered for this host.</p>','',null);
      return;
    }
    const rows=channels.map(item=>{
      const label=channelName[item.id] || item.id;
      const state=[];
      if (item.scanRequested!=null) state.push('Queued since '+fmt(item.scanRequested));
      if (item.scanStartedAt!=null) state.push('Scan started · '+fmt(item.scanStartedAt)+' · awaiting report');
      else if (item.scanOfferedAt!=null) state.push('Offered to agent · '+fmt(item.scanOfferedAt));
      else if (item.scanRequested!=null && item.lastContact>item.scanRequested) state.push('Agent contacted · waiting for scan start');
      if (item.scanError) state.push('Last scan failed · '+fmt(item.scanErrorAt)+' · '+item.scanError);
      else if (item.scanRequested==null) state.push(item.lastScan?'Last inventory · '+fmt(item.lastScan):'First inventory');
      return '<label class="picker-row"><input type="checkbox" name="channel" value="'+esc(item.id)+'" checked> <b>'+esc(label)+'</b><small>'+esc(state.join(' · '))+'</small></label>';
    }).join('');
    showDialog('Queue inventory scan · '+host.name,
      'Choose the registered package channels to rescan. The request runs when each agent next contacts Patchplan.',
      rows+'<p class="muted">This refreshes package inventory and update offers. It does not install updates or restart the host.</p>',
      'Queue scan',async form=>{
        const selected=form.getAll('channel');
        if (!selected.length) throw new Error('Select at least one agent channel.');
        const queued=await fetch('/api/schedule/inventory/rescan',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({host:host.id,channels:selected})});
        const result=await queued.json();
        if (!queued.ok) throw new Error(result.message || 'Could not queue inventory scans.');
        await load();
        const requeued=new Set(result.requeued ?? []);
        const refreshed=selected.filter(channel=>requeued.has(channel)).map(channel=>channelName[channel] || channel);
        const newlyQueued=selected.filter(channel=>!requeued.has(channel)).map(channel=>channelName[channel] || channel);
        const details=[refreshed.length?'request refreshed for '+refreshed.join(' and '):'',
          newlyQueued.length?'queued for '+newlyQueued.join(' and '):''].filter(Boolean).join('; ');
        return 'Inventory scan '+details+'. It will run when the agent next contacts Patchplan.';
      });
  } catch(error) { notify(error.message || 'Could not queue an inventory scan.'); }
}
function hostTable(items) {
  if (!items.length) return '<div id="host-results">'+emptyState('server','No matching hosts',data().hosts.length?'Adjust the filters to see more hosts.':'Add a host or import your inventory.',data().hosts.length||view!=='hosts'?'':btn('Add host','host-new','plus','primary'))+'</div>';
  const limit = 25;
  const sorted = groupBy ? [...items].sort((a,b)=>a[groupBy].localeCompare(b[groupBy],'en')) : items;
  const maxPage = Math.ceil(items.length/limit);
  const currentPage = Math.min(hostPage,maxPage);
  const start = (currentPage - 1)*limit;
  const pageItems = sorted.slice(start,start+limit);
  const rows = pageItems.map((h,i) => {
    if (view === 'agents') return agentRow(h);
    const groupRow = groupBy && (i===0||pageItems[i-1][groupBy]!==h[groupBy]) ? '<tr class="group-row"><th colspan="7" scope="rowgroup">'+esc(h[groupBy])+'</th></tr>' : '';
    const removal = removalStatus(h);
    const rollout = rolloutFor(h);
    const restart = !demo && !removal && rebootRequired.has(h.id)
      ? '<small class="host-reboot-status">Restart required</small>' : '';
    return groupRow + '<tr><td><button class="text-btn host-link" data-action="host:'+esc(h.id)+'"><span class="host-icon '+esc(h.os.toLowerCase())+'">'+icon(h.os==='Windows'?'windows':'linux',16)+'</span><b>'+esc(h.name)+'</b></button>'+restart+'</td>'+
      '<td><b class="cell-major">'+esc(h.os)+'</b><small>'+esc(displayedOsVersion(h))+'</small></td><td><b class="cell-major">'+esc(h.env)+'</b><small>'+esc(h.site)+'</small></td>'+
      '<td>'+esc(h.group)+'</td><td>'+(removal || '<span title="'+esc(rollout.reason)+'">'+tag(rollout.state)+'</span>')+'</td><td class="next-cell">'+esc(rollout.nextAction || h.next || '—')+'</td><td class="time-cell">'+fmt(rollout.verified)+'</td></tr>';
  }).join('');
  return '<div id="host-results"><div class="table-wrap"><table><thead><tr><th>Hostname</th>'+(view === 'agents' ? '<th>Agent status</th><th class="agent-channel-column">Channel</th><th class="agent-channel-column">Channel</th><th>Actions</th>' : '<th>Operating system</th><th>Environment / site</th><th>Host group</th><th>Rollout status</th><th>Next action</th><th>Verified</th>')+'</tr></thead><tbody>'+rows+'</tbody></table></div>'+
    pager(currentPage,maxPage,'host-page',(start+1)+'–'+(start+pageItems.length)+' of '+items.length+' hosts')+'</div>';
}
const pager = (current,total,action,label) => '<div class="table-foot"><span>'+esc(label)+'</span><div class="actions"><button type="button" class="button" data-action="'+action+':'+(current-1)+'" '+(current<=1?'disabled':'')+'>Previous</button><button type="button" class="button" data-action="'+action+':'+(current+1)+'" '+(current>=total?'disabled':'')+'>Next</button></div></div>';
function inventory() {
  const d = data();
  return header('Host inventory','Manage hosts and track each one from planning through verification.',btn('Refresh','reload','history')+btn('Export CSV','export','download')+btn('Import CSV','import','upload')+btn('Bulk edit','hosts-bulk','layers')+btn('Add host','host-new','plus','primary'))+
    '<section class="panel inventory">'+panelTitle('Inventoried hosts','Search, filter or group by operating system, environment, site or host group.')+
    filterBar(d.hosts)+hostTable(getHosts())+'</section>';
}
function agentView() {
  const d = data(), agentCounts = agentViewStates.map(a => d.hosts.filter(h=>contact(h).status===a).length);
  return header('Agent status','Identify hosts with missing agents, stale contact or unknown status.',btn('Install agent','agent-install','download')+(!demo&&securityInfo?.role==='admin'?btn('Update all agents','agent-update-all','download'):'')+btn('Refresh contact','refresh-contacts','history')+btn('Contact threshold · '+d.threshold+' h','threshold','clock'))+
    (!demo && contactError ? '<p class="scheduler-message" role="status">'+esc(contactError)+'</p>' : '')+
    metrics(agentViewStates.map((a,i)=>[a,agentCounts[i],
      ['All expected channels contacted recently','No registered agent','Last contact exceeds the threshold','Registered agent has yet to connect','Expected channels have different contact states','Contact status unavailable'][i],
      ['activity','server','alert','clock','alert','info'][i],['green','amber','red','blue','amber','blue'][i],'agent-filter:'+i]))+
    '<section class="panel inventory">'+panelTitle('Agent inventory',demo?'Demo mode displays sample agent reports.':'Versions are reported per agent channel. Automatic updates are '+(agentAutoUpdate?'enabled.':'disabled.')+(agentTargetRelease?' Server release '+agentTargetRelease+'.':''))+filterBar(d.hosts)+hostTable(getHosts())+'</section>';
}
function agentRow(host) {
  const summary = contact(host);
  const runners = agentContacts?.get(host.id) ?? [];
  const admin = !demo && securityInfo?.role==='admin';
  const channelIds = host.os==='Windows' ? ['windows-update','winget'] : ['linux'];
  const [primaryChannel, secondaryChannel] = channelIds.map(channel=>{
    const runner = runners.find(entry=>entry.channel===channel);
    const status = channelContact(runner);
    const updateStatus = runner && (runner.update_requested!=null ? 'Update queued · waiting for an idle HTTPS poll' : runner.update_available ? 'Update available' : runner.migration_available ? 'Go migration available' : '');
    return '<div class="agent-channel"><b>'+esc(channelName[channel])+'</b>'+
      '<div class="agent-channel-status">'+tag(status.status)+'<div class="agent-channel-details">'+
      (runner ? '<small>'+esc(runner.agent_version || 'Version unreported')+
        (updateStatus?' · '+esc(updateStatus):'')+'</small>' : '')+
      (status.lastSeen ? '<small>Last contact '+fmt(status.lastSeen)+'</small>' : '')+'</div></div>'+
      (admin&&(runner?.update_available || runner?.migration_available)&&runner.update_requested==null?'<button type="button" class="button" data-action="agent-update:'+esc(host.id)+
        '" data-channel="'+esc(channel)+'" aria-label="Update '+esc(channelName[channel])+' agent">'+(runner.update_available?'Update agent':'Migrate to Go')+'</button>':'')+'</div>';
  });
  const trivy = !demo && host.os==='Linux' ? runners.find(runner=>runner.channel==='linux') : null;
  const scanner = trivy ? '<div class="agent-channel"><b>Trivy</b><div class="agent-channel-status">'+
    (trivy.trivyAvailable ? tag(trivy.trivyStatus || 'Not scanned',({Completed:'green',Scanning:'blue',Queued:'amber',Failed:'red','Partial results':'amber','Coverage unverified':'amber'})[trivy.trivyStatus]) : '<small>'+esc(trivy.trivyCapabilityStatus==='awaiting'?'Awaiting agent capability report':'Scan capability unavailable')+'</small>')+
    '<a class="text-btn" href="/vulnerabilities?host='+encodeURIComponent(host.id)+'">Scan results</a></div></div>' : '';
  return '<tr><td><button type="button" class="text-btn" data-action="agent-host:'+esc(host.id)+'"><b>'+
    esc(host.name)+'</b></button><small>'+esc(host.os+' · '+host.site)+'</small></td><td>'+
    tag(summary.status)+'</td><td>'+primaryChannel+'</td><td>'+(secondaryChannel || scanner || '—')+'</td><td>'+
    (admin?'<button type="button" class="button" data-action="agent-token:'+esc(host.id)+'">Manage token</button>':'')+'</td></tr>';
}

function queueAllAgentUpdates() {
  showDialog('Update all agents','Queue the latest runtime for eligible agent channels across the workspace.',
    '<p>Agents download the update over HTTPS when idle. This applies to every eligible host, including hosts outside the current filter.</p>',
    'Queue updates',async ()=>{
      const response=await fetch('/api/schedule/agent-update',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({all:true})});
      const result=await response.json();
      if (!response.ok) throw new Error(result.message || 'Could not queue agent updates.');
      await updateContacts();
      return result.queued ? result.queued+' agent channel(s) queued.' : 'No additional agent channels need an update.';
    });
}

async function queueAgentUpdate(host, channel, button) {
  button.disabled=true;
  try {
    const response=await fetch('/api/schedule/agent-update',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({host,channel})});
    if (!response.ok) throw new Error((await response.json()).message || 'Could not queue the agent update.');
    await updateContacts();
    notify('Agent update queued for the next idle HTTPS poll.');
  } catch (error) {
    notify(error.message);
  } finally { button.disabled=false; }
}

const isAlpineHost = (os, version) => os==='Linux' && /\balpine\b/i.test(version || '');
const alpinePrerequisites = () => '<p>Run as root on the Alpine host to install the prerequisites.</p>'+
  '<pre class="preline">apk add bash python3 util-linux shadow musl-utils ca-certificates</pre>';

function alpineHostSaved(hostId) {
  const canEnroll = securityInfo?.role==='admin';
  showDialog('Install the Alpine agent','Host saved. Complete these steps to bring it online.',
    alpinePrerequisites()+
    '<p>'+ (canEnroll?'Open Manage token to create the Linux credential.':'Ask a Patchplan administrator to create the Linux credential in Manage token.')+
    ' Run the Linux installation command on the host as root. Then check <a href="/#agents" data-nav="agents" data-close-dialog>Agent status</a> for first contact.</p>',
    '',null,canEnroll?btn('Manage token','agent-token:'+hostId,'shield'):'');
}

function agentTokenForm(host) {
  if (!host) return;
  const channels = (host.os==='Linux'?['linux']:['windows-update','winget']).map(c=>[channelName[c],c]);
  const enterprise=securityInfo?.enterprise;
  showDialog('Manage agent · '+host.name,enterprise?'Enrollment codes expire after 15 minutes and are tied to the device certificate.':'Each channel has its own token.',
    field('Agent channel',select('channel',channels,channels[0][1]))+
    field('Action',select('token-action',[[enterprise?'Create enrollment code':'Create new token','create'],['Revoke credentials','revoke']],'create'))+
    (enterprise?field('Device certificate fingerprint (SHA-256)',input('fingerprint','','maxlength="100" placeholder="SHA-256 fingerprint"')):''),
    'Apply',async form=>{
      const revoke = get(form,'token-action') === 'revoke', channel = get(form,'channel');
      busy = true;
      try {
        const response = await fetch('/api/schedule/runner',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({host:host.id,channel,fingerprint:get(form,'fingerprint'),revoke})});
        const result = await response.json();
        if (!response.ok) throw new Error(result.message || 'Could not manage the token.');
        await refreshContacts();
        if (!revoke && securityInfo?.mode==='home') await refreshSecurity();
        return revoke?'Token revoked.':{token:result.token,expires:result.expires,channel,alpine:isAlpineHost(host.os,displayedOsVersion(host))};
      } finally { busy = false; }
    });
}

async function refreshRolloutView(background = false) {
  await Promise.all([refreshRollout(),refreshContacts(background)]);
  if (!demo && view==='guide' && (!background || canRefreshInBackground())) render();
}

function guideView() {
  const title = header('Rollout Status','Review agent contact, patch inventory and maintenance evidence. An interrupted job triggers a fresh scan. Review its complete results and release the host only after confirming it is idle and has no pending restart.',
    demo ? '' : btn('Refresh','refresh-rollout','history'));
  const hosts = data().hosts;
  const notice = demo ? 'Demo mode · Sample host records.' :
    rolloutError ? 'Could not refresh rollout status. Showing the last available evidence.' :
    rolloutCheckedAt ? 'Last checked '+fmt(rolloutCheckedAt)+'.' : 'Loading rollout status…';
  const checks = hosts.map(host=>{
    const report = rolloutFor(host);
    const channels = agentContacts?.get(host.id) ?? [];
    const contactEvidence = demo || !agentContacts || !channels.length
      ? contact(host).status+(contact(host).lastSeen?' · '+fmt(contact(host).lastSeen):'')
      : channels.map(runner=>{
        const state = channelContact(runner);
        return (channelName[runner.channel] ?? runner.channel)+' · '+state.status+
          (state.lastSeen?' · '+fmt(state.lastSeen):'');
      }).join(' / ');
    const issues = (report.inventoryIssues ?? []).map(issue=>(channelName[issue.channel] ?? issue.channel)+' · '+issue.reason);
    if (report.pilotGate) issues.unshift(report.pilotGate==='paused'?'Pilot rollout paused':'Awaiting pilot verification');
    if (report.offers) issues.unshift(report.offers+' reported update offers'+(report.awaitingScan?' · awaiting a new scan':''));
    return {host,report,contactEvidence,issues};
  });
  const verified = checks.filter(row=>row.report.state==='Verified').length;
  const attention = checks.filter(row=>['Failed','Action required','Restart required'].includes(row.report.state)).length;
  const visible = checks.filter(({report})=>!rolloutFilter || (rolloutFilter==='attention' ? ['Failed','Action required','Restart required'].includes(report.state) : !['Verified','Failed','Action required','Restart required'].includes(report.state)));
  const rows = visible.map(({host,report,contactEvidence,issues})=>'<tr><td><button type="button" class="text-btn" data-action="agent-host:'+esc(host.id)+'">'+esc(host.name)+'</button></td>'+
    '<td>'+tag(report.state)+'</td><td>'+esc(contactEvidence)+'</td><td>'+esc([...issues,...(report.inventoryEvidence ?? []).filter(item=>item.received).map(item=>
      (channelName[item.channel] ?? item.channel)+' · '+(item.current?'Current inventory':'Previous inventory')+' · '+fmt(item.received))].join(' / ') || '—')+'</td>'+
    '<td>'+esc(report.error || report.reason || host.evidence || '—')+(report.nextAction?'<small>'+esc(report.nextAction)+'</small>':'')+'</td><td>'+fmt(report.verified)+'</td></tr>').join('');
  return title+'<p class="scheduler-message" role="status">'+esc([notice, !demo && contactError].filter(Boolean).join(' '))+'</p>'+
    metrics([['Verified',verified,'Current agent and patch evidence','shield','green'],
      ['Needs attention',attention,'Failed, action or restart required','alert','amber'],
      ['Awaiting verification',hosts.length-verified-attention,'Planned, in progress or unknown','clock','blue']])+
    '<section class="panel space-top">'+panelTitle('Host checks','Status and evidence are derived from reports received by Patchplan.')+
    '<div class="filter-bar">'+select('rollout-filter',[['All statuses',''],['Needs attention','attention'],['Awaiting verification','awaiting']],rolloutFilter,'id="rollout-filter" aria-label="Rollout status"')+'</div>'+
    (rows?'<div class="table-wrap"><table><thead><tr><th>Host</th><th>Status</th><th>Agent contact</th><th>Patch inventory</th><th>Evidence / next check</th><th>Verified</th></tr></thead><tbody>'+rows+'</tbody></table></div>':
      emptyState('server',hosts.length?'No matching hosts':'No hosts registered',''))+'</section>'+
    '<details class="space-top"><summary>Manual rollout records</summary>'+manualRolloutRecords()+'</details>';
}

function manualRolloutRecords() {
  const d = data();
  return '<div class="guide-grid space-top">'+guide.map(({title,icon:glyph,note,tasks},i)=>{
      const count = tasks.filter((_,j)=>d.guide.includes(guideTaskKey(i,j))).length;
      return '<section class="panel guide-panel" id="phase-'+i+'"><div class="guide-title"><span class="metric-icon '+(count===tasks.length?'green':'blue')+'">'+icon(glyph,22)+'</span><div><h2>'+title+'</h2><p>'+note+'</p></div></div>'+
        '<div class="checklist">'+tasks.map((task,j)=>'<label><input type="checkbox" data-task="'+guideTaskKey(i,j)+'" '+(d.guide.includes(guideTaskKey(i,j))?'checked':'')+'><span>'+esc(task)+'</span></label>').join('')+'</div>'+
        '<div class="guide-foot">'+tag(count===tasks.length?'Completed':count?'Started':'Planned',count===tasks.length?'green':count?'blue':'neutral')+
        btn('Evidence','guide-note:'+i,'clipboard','subtle')+'</div>'+
        (d.guideNotes?.[i]?'<p class="guide-notes">'+esc(d.guideNotes[i])+'</p>':'')+'</section>';
    }).join('')+'</div>';
}

function historyView() {
  const list = data().history, maxPage = Math.max(1,Math.ceil(list.length/30)), page = Math.min(historyPage,maxPage), start = (page-1)*30;
  return header('Change history','Review changes to the inventory, run results, checks and settings.',
    !demo && securityInfo?.role==='admin'?'<a class="button" href="/api/security/audit">Security audit (JSON)</a>':'')+
    '<section class="panel">'+panelTitle('Change history')+
    (list.length?'<div class="table-wrap"><table><thead><tr><th>Time ('+timeZone+')</th><th>Change</th><th>Details</th></tr></thead><tbody>'+
      list.slice(start,start+30).map(item=>'<tr><td>'+fmt(item.time)+'</td><td><b>'+esc(item.title)+'</b></td><td>'+esc(item.detail)+'</td></tr>').join('')+
      '</tbody></table></div>'+pager(page,maxPage,'history-page',(start+1)+'–'+Math.min(start+30,list.length)+' of '+list.length+' changes'):
      emptyState('history','No history yet','Changes are recorded when you save information or complete checks.'))+'</section>'+
    archivedPatchRuns();
}

function archivedPatchRuns() {
  const d=data();
  if (!d.runs.length) return '';
  const hostNames=new Map(d.hosts.map(h=>[h.id,h.name]));
  return '<section class="panel space-top">'+panelTitle('Archived manual runs','Recorded results from the previous workspace.')+
    '<div class="archived-runs">'+d.runs.slice().reverse().map(run=>'<details><summary>'+esc(run.name)+'</summary>'+
      '<div class="table-wrap"><table><thead><tr><th>Host</th><th>Status</th><th>Installed packages</th><th>Evidence</th></tr></thead><tbody>'+
      run.targets.map(target=>{
        const item=outcome(run,target);
        return '<tr><td>'+esc(hostNames.get(target)??target)+'</td><td>'+tag(item.state)+'</td><td class="preline">'+esc(item.packages||'—')+
          '</td><td class="preline">'+esc([item.evidence,item.error].filter(Boolean).join('\n')||'—')+'</td></tr>';
      }).join('')+'</tbody></table></div></details>').join('')+'</div></section>';
}

const dialog = $('#dialog');
let onSubmit, returnFocus;
function showDialog(title, subtitle, body, submit, handler, footerStart = '') {
  if (!dialog.open) returnFocus = document.activeElement;
  onSubmit = handler;
  dialog.innerHTML = '<form id="edit-form"><header class="dialog-head"><div><h2 id="dialog-title" tabindex="-1">'+esc(title)+'</h2><p>'+esc(subtitle)+'</p></div>'+
    '<button type="button" class="icon-btn" data-action="close" aria-label="Close">'+icon('close')+'</button></header>'+
    '<div class="dialog-body">'+body+'<p class="form-error" id="form-error" role="alert"></p></div><footer>'+footerStart+'<button type="button" class="button" data-action="close">Cancel</button>'+
    (submit?'<button type="submit" class="button primary">'+esc(submit)+'</button>':'')+'</footer></form>';
  if (!dialog.open) dialog.showModal();
  else $('#dialog-title').focus();
}
const get = (form, key) => String(form.get(key)??'').trim();
const validateTime = (time,label) => {
  if (!time || Date.parse(time) > Date.now()) throw new Error(label+' must be a date and time in the past.');
};
function removeHostForm(host) {
  if (!host || busy || demo || securityInfo?.role!=='admin' || removalStatus(host)) return;
  showDialog('Delete host · '+host.name,'This cancels waiting maintenance jobs for the host and queues removal of its registered agents.',
    '<p>The host remains in inventory until every registered channel confirms removal. Agents that are offline or need an upgrade remain pending.</p>'+
    '<label class="check-inline"><input type="checkbox" name="confirmRemoval" required> I confirm removal of this host and its Patchplan agents</label>',
    'Delete host and uninstall agents',async form=>{
      busy = true;
      try {
        const response=await fetch('/api/schedule/host-removal',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({host:host.id,confirmed:form.has('confirmRemoval')})});
        const result=await response.json();
        if (!response.ok) throw new Error(result.message || 'Could not request host removal.');
        await load();
        return result.finished?'Host removed.':'Agent removal requested.';
      } finally { busy = false; }
    });
}

function hostRemovalForm(host) {
  const rows = hostRemovals.filter(row=>row.host===host.id && ['sent','failed'].includes(row.state));
  const summary = '<div>'+removalStatus(host)+'</div>';
  const forceButton = securityInfo?.role==='admin'
    ? '<button type="button" class="button danger" data-action="force-removal:'+esc(host.id)+'">Force removal…</button>' : '';
  if (securityInfo?.role!=='admin' || !rows.length) {
    return showDialog(host.name,'Agent removal is pending.',summary,'',null,forceButton);
  }
  showDialog(host.name,'Confirm local agent removal',summary+
    '<p>Confirm only after checking that the selected channel’s scheduled task or timer and its Patchplan files are gone from this host.</p>'+
    field('Agent channel',select('removal-channel',rows.map(row=>[channelName[row.channel] || row.channel,row.channel]),rows[0].channel))+
    '<label class="check-inline"><input type="checkbox" name="confirmRemoval" required> I verified that this channel was removed from the host</label>',
    'Confirm local removal',async form=>{
      busy = true;
      try {
        const response=await fetch('/api/schedule/host-removal',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({host:host.id,channel:get(form,'removal-channel'),action:'confirm-local-removal',confirmed:form.has('confirmRemoval')})});
        const result=await response.json();
        if (!response.ok) throw new Error(result.message || 'Could not confirm local agent removal.');
        await load();
        return result.finished?'Host removed.':'Local removal confirmed for this channel.';
      } finally { busy = false; }
    },forceButton);
}


function forceRemovalForm(host) {
  if (!host || busy || demo || securityInfo?.role!=='admin') return;
  const removal = hostRemovals.find(row=>row.host===host.id);
  if (!removal) return;
  showDialog('Force removal · '+host.name,'Remove this host from Patchplan and revoke its agent credentials.',
    '<p>The host will be dropped from schedules and can be added again. Any agent still installed on the host may need local cleanup or reinstallation.</p>'+
    '<label class="check-inline"><input type="checkbox" name="confirmRemoval" required> I confirm removal without agent confirmation</label>',
    'Force removal',async form=>{
      busy = true;
      try {
        const response=await fetch('/api/schedule/host-removal',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({host:host.id,removalId:removal.id,action:'force-removal',confirmed:form.has('confirmRemoval')})});
        const result=await response.json();
        if (!response.ok) throw new Error(result.message || 'Could not force host removal.');
        await load();
        return 'Host removed and agent credentials revoked.';
      } finally { busy = false; }
    });
}

function mountHostActivityTabs(form, host) {
  const body=form.querySelector('.dialog-body');
  const inventory=document.createElement('section');
  inventory.id='host-panel-inventory';
  const formError=body.querySelector('#form-error');
  while (body.firstChild!==formError) inventory.append(body.firstChild);
  body.prepend(inventory);

  const tabs=document.createElement('nav');
  tabs.className='host-card-tabs';
  tabs.setAttribute('aria-label','Host card sections');
  body.prepend(tabs);
  const views=[['inventory','Host details'],['installation','Latest installation'],
    ['reboot','Latest reboot'],['events','Agent logs']];
  const panels=new Map([['inventory',inventory]]);
  for (const [key,label] of views) {
    if (key!=='inventory') {
      const panel=document.createElement('section');
      panel.id='host-panel-'+key;
      panel.hidden=true;
      body.insertBefore(panel,formError);
      panels.set(key,panel);
    }
    const button=document.createElement('button');
    button.type='button';
    button.className='button';
    button.dataset.hostActivityTab=key;
    button.setAttribute('aria-controls',panels.get(key).id);
    button.setAttribute('aria-pressed',String(key==='inventory'));
    button.textContent=label;
    tabs.append(button);
  }

  function renderActivity(key, data) {
    if (key==='events') {
      const events=[...data.events];
      for (const scan of data.scans) {
        if (scan.scanError && !events.some(event=>event.recorded===scan.scanErrorAt && event.channel===scan.channel && event.kind==='inventory failure')) {
          events.push({channel:scan.channel,recorded:scan.scanErrorAt,kind:'inventory failure',message:scan.scanError});
        }
      }
      events.sort((a,b)=>b.recorded-a.recorded);
      return '<p class="muted">Recent inventory and maintenance events received by Patchplan.</p>'+
        (events.length ? '<ul class="host-agent-events">'+events.map(event=>
          '<li><b>'+esc(fmt(event.recorded)+' · '+(channelName[event.channel] || event.channel)+' · '+event.kind)+
          '</b><pre class="host-activity-output">'+esc(event.message)+'</pre></li>').join('')+'</ul>' :
          '<p>No agent events recorded yet.</p>');
    }
    const job=data[key];
    if (!job) return '<p>No '+(key==='reboot'?'restart':'installation')+' result has been reported for this host.</p>';
    const report=job.report;
    const outcomeLabel={installed:'Installed',verified:'Restart verified',noop:'No changes',failed:'Failed',
      action:'Action required',unknown:'Verification pending',running:'Maintenance in progress'}[job.state] ?? job.state;
    return '<h3>'+esc(job.name)+'</h3><p>'+esc((channelName[job.channel] || job.channel)+' · '+outcomeLabel)+
      '</p><p class="muted">'+esc('Started '+fmt(job.started)+' · Result recorded '+fmt(job.finished))+
      '</p><pre class="host-activity-output">'+esc(report.message || 'No result details reported.')+'</pre>'+
      (report.installed ? '<h4>Reported package changes</h4><pre class="host-activity-output">'+esc(report.installed)+'</pre>' : '')+
      (key==='installation' ? '<h4>Package manager output</h4>'+
        (report.packageOutput ? '<pre class="host-activity-output" tabindex="0">'+esc(report.packageOutput)+'</pre>' :
          '<p class="muted">No package manager output was reported for this run.</p>') : '')+
      (report.reboot ? '<p>Agent reported that a restart is required.</p>' : '');
  }

  let selected='inventory';
  let request=0;
  tabs.addEventListener('click',async event=>{
    const button=event.target.closest('[data-host-activity-tab]');
    if (!button) return;
    selected=button.dataset.hostActivityTab;
    const generation=++request;
    for (const control of tabs.children) {
      control.setAttribute('aria-pressed',String(control===button));
    }
    for (const [key,panel] of panels) panel.hidden=key!==selected;
    for (const control of form.querySelectorAll('footer .host-footer-actions, footer button[type="submit"]')) {
      control.hidden=selected!=='inventory';
    }
    if (selected==='inventory') return;
    const panel=panels.get(selected);
    panel.textContent='Loading…';
    try {
      const response=await fetch('/api/schedule/host-activity?host='+encodeURIComponent(host.id));
      const data=await response.json();
      if (!response.ok) throw new Error(data.message || 'Could not load host activity.');
      if (generation===request && panel.isConnected) panel.innerHTML=renderActivity(selected,data);
    } catch (error) {
      if (generation===request && panel.isConnected) panel.textContent=error.message;
    }
  });
  form.addEventListener('submit',event=>{
    if (selected!=='inventory') {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  },true);
}

function hostForm(h) {
  if (h && removalStatus(h)) return hostRemovalForm(h);
  const item = h ?? {os:'Linux',state:'Planned',agent:'Unknown'};
  const automatic = h && !demo ? rolloutFor(h) : null;
  const reportedVersion = h ? reportedOsVersion(h) : '';
  showDialog(h?h.name:'Add host', h?'Edit inventory and record checks. Times use your device time zone.':'Enter host, environment and agent details.',
    '<section data-alpine-prerequisites class="agent-install-section" hidden><h3>Alpine prerequisites</h3>'+
    alpinePrerequisites()+'<p>After saving, create the Linux credential in Agent status and run the installation command as root.</p></section>'+
    '<div class="form-grid">'+
    field('Hostname',input('name',item.name,'required maxlength="200"'))+
    field('Operating system',select('os',oses,item.os))+
    field('OS version',input('osVersion',reportedVersion || item.osVersion,'maxlength="120" placeholder="For example, Alpine 3.x"'+(reportedVersion?' readonly':''))+
      (reportedVersion?'<small class="muted" data-os-version-source>Reported by the agent</small>':''))+
    field('Site',input('site',item.site,'required maxlength="100"'))+
    field('Environment',input('env',item.env,'required maxlength="100"'))+
    field('Host group',input('group',item.group,'required maxlength="100"'))+
    field(demo?'Rollout status':'Recorded rollout status',automatic?
      input('state',automatic.state,'readonly title="'+esc(automatic.reason)+'"'):select('state',states,item.state))+
    (demo ? field('Agent status',select('agent',agents,item.agent))+
      field('Last observed agent report',input('report',localTime(item.report),'type="datetime-local"')) : '')+
    field(demo?'Verified at':'Verification time',input('verified',localTime(automatic ? automatic.verified : item.verified),'type="datetime-local"'+(automatic?' readonly':'')))+
    field('Verification evidence',area('evidence',automatic ? (automatic.inventoryEvidence ?? []).map(item=>(channelName[item.channel] ?? item.channel)+' · '+
      (item.received?(item.current?'Current inventory':'Previous inventory')+' · '+fmt(item.received):'No inventory received')).join('\n') : item.evidence,(automatic?'readonly ':'')+'maxlength="2000" placeholder="For example, a log, agent report or completed check"'),true)+
    field('Error type',select('errorType',[['None recorded',''],...errors],item.errorType))+
    field('Next action',input('next',automatic?.nextAction || item.next,'maxlength="200"'+(automatic?' readonly':'')))+
    field('Error message',area('error',automatic ? (automatic.error || (automatic.state==='Verified'?'No issues reported':'Current evidence is unavailable.')) : item.error,(automatic?'readonly ':'')+'maxlength="4000"'),true)+
    field('Note',area('note',item.note,'maxlength="2000"'),true)+'</div>',
    'Save host', async form=>{
      const record = {id:h?.id??id()};
      for (const key of ['name','os','osVersion','site','env','group','state','evidence','errorType','next','error','note']) record[key]=get(form,key);
      if (reportedVersion && record.os===item.os) record.osVersion = item.osVersion ?? '';
      if (['name','site','env','group'].some(k=>!record[k])) throw new Error('Enter a hostname, site, environment and host group.');
      record.agent = demo ? get(form,'agent') : item.agent ?? 'Unknown';
      record.report = demo && get(form,'report')!==localTime(item.report) ? readTime(get(form,'report')) : item.report ?? '';
      record.verified = get(form,'verified')===localTime(item.verified) ? item.verified ?? '' : readTime(get(form,'verified'));
      if (demo && (record.agent==='Reporting' || record.report)) validateTime(record.report,'The agent report time');
      if (automatic) Object.assign(record,{state:item.state, verified:item.verified ?? '', evidence:item.evidence ?? '',error:item.error ?? '',next:item.next ?? ''});
      if (!automatic && (record.verified || record.state==='Verified')) validateTime(record.verified,'The verification time');
      if (!automatic && record.state==='Verified' && !record.evidence) throw new Error('Enter evidence before marking the host as verified.');
      if (!automatic && record.state==='Failed' && (!record.errorType || !record.error)) throw new Error('Enter an error type and message.');
      await commit(d=>{
        if (d.hosts.some(other=>other.id!==record.id&&keyFor(other)===keyFor(record))) throw new Error('A host with the same name, site and environment already exists.');
        if (h) d.hosts[d.hosts.findIndex(row=>row.id===h.id)] = record;
        else d.hosts.push(record);
      },{title:h?'Host updated':'Host added',detail:(h&&h.name!==record.name?h.name+' → ':'')+record.name+' · '+record.state+(record.errorType?' · '+record.errorType:'')});
      return !h && !demo && isAlpineHost(record.os,record.osVersion) ? {alpineHost:record.id} : 'Host saved.';
    }, h?'<div class="host-footer-actions">'+hostDeleteControl(h)+
      (!demo && ['admin','operator'].includes(securityInfo?.role)?btn('Queue inventory scan','inventory-scan:'+h.id,'history'):'')+
      (!demo && h.os==='Windows'?'<a class="button" href="/package-inventory?host='+encodeURIComponent(h.id)+'">Installed applications</a>':'')+
      ((!demo || sampleHostIds.has(h.id))?'<a class="button" href="/patches?host='+encodeURIComponent(h.id)+'">Open patch management</a>':'')+
      (!demo && ['admin','operator'].includes(securityInfo?.role) && rebootRequired.has(h.id)?
        '<a class="button reboot-warning" href="/schedules?reboot='+encodeURIComponent(h.id)+'">Restart host</a>':'')+'</div>':'');
  const form = $('#edit-form');
  if (h && !demo) mountHostActivityTabs(form,h);
  if (reportedVersion) {
    const version = form.elements.osVersion;
    const source = form.querySelector('[data-os-version-source]');
    let manualVersion = '';
    form.elements.os.addEventListener('change',()=>{
      if (!version.readOnly) manualVersion = version.value;
      const useReport = form.elements.os.value === item.os;
      version.readOnly = useReport;
      version.value = useReport ? reportedVersion : manualVersion;
      source.hidden = !useReport;
    });
  }
  const updateAlpineHint=()=>{
    form.querySelector('[data-alpine-prerequisites]').hidden = demo ||
      !isAlpineHost(form.elements.os.value,form.elements.osVersion.value);
  };
  form.elements.os.addEventListener('change',updateAlpineHint);
  form.elements.osVersion.addEventListener('input',updateAlpineHint);
  updateAlpineHint();
}
function importForm() {
  showDialog('Import hosts','Import an inventory CSV file. Commas and semicolons are supported.',
    '<div class="form-grid">'+field('CSV file',input('file','','type="file" accept=".csv,text/csv"'),true)+
      field('Paste CSV',area('csv','','placeholder="hostname;os;site;environment;group"'),true)+'</div>'+
      '<p class="muted">Required columns are <code>hostname;os;site;environment;group</code>. Optional columns include <code>os version</code>, <code>agent status</code>, <code>last report</code>, <code>next action</code> and <code>note</code>. Use ISO 8601 with a time zone for report timestamps. Existing hosts are matched by hostname, site and environment.</p>',
    'Import',async form=>{
      const file = form.get('file');
      if (file?.size > 1800000) throw new Error('The CSV is too large. Split it into smaller files.');
      const hosts = importCsv(file?.size ? await file.text() : get(form,'csv'));
      let added = 0;
      await commit(d=>{
        const keys = new Set(d.hosts.map(keyFor));
        for (const h of hosts) {
          if (keys.has(keyFor(h))) continue;
          keys.add(keyFor(h));
          d.hosts.push(h);
          added++;
        }
        if (!added) throw new Error('All rows match existing hosts.');
      },{title:'CSV-import',get detail(){return added+' hosts added · '+(hosts.length-added)+' duplicates skipped';}});
      return added+' hosts imported. '+(hosts.length-added)+' duplicates skipped.';
    });
}
async function downloadCsv() {
  if (!demo) await Promise.all([refreshContacts(),refreshRollout()]);
  const d = data();
  const lines = [['hostname','os','site','environment','group','os version','agent status','last report','rollout status','verified at','verification evidence','error type','error message','next action','note','patchplan agent status','patchplan last contact','automatic rollout status','automatic verification time'],
    ...getHosts().map(h=>[h.name,h.os,h.site,h.env,h.group,displayedOsVersion(h),agentStatus(h,d.threshold),h.report,h.state,h.verified,h.evidence,h.errorType,h.error,nextStep(h,contact(h).status),h.note,contact(h).status,contact(h).lastSeen?new Date(contact(h).lastSeen).toISOString():'',
      demo?'':rolloutFor(h).state,!demo && rolloutFor(h).verified ? new Date(rolloutFor(h).verified).toISOString() : ''])];
  const url = URL.createObjectURL(new Blob(['\uFEFF'+lines.map(row=>row.map(csvCell).join(';')).join('\r\n')],{type:'text/csv;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = demo?'patchplan-sample-hosts.csv':'patchplan-hosts.csv';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),500);
}

function picker(items, chosen, fixed = []) {
  if (!items.length) return '<p class="muted">Add at least one host before scheduling a run.</p>';
  return '<fieldset class="picker"><legend>Hosts</legend><div class="picker-search"><input type="search" id="picker-search" placeholder="Search by host, OS, site, environment or group" aria-label="Search target hosts">'+
    '<button type="button" class="button" data-action="pick-all">Select visible</button><button type="button" class="button" data-action="pick-none">Clear visible</button></div>'+
    '<p class="muted picker-count" id="picker-count"></p><div class="picker-items">'+items.map(h=>'<label class="picker-row" data-picker="'+esc([h.name,h.os,h.site,h.env,h.group].join(' ').toLowerCase())+'">'+
      '<input type="checkbox" name="'+(fixed.includes(h.id)?'fixedTarget':'target')+'" value="'+esc(h.id)+'" '+(chosen.includes(h.id)?'checked':'')+' '+(fixed.includes(h.id)?'disabled':'')+'>'+
      '<span><b>'+esc(h.name)+'</b><small>'+esc([h.os,h.site,h.env,h.group].join(' · '))+'</small></span></label>').join('')+'</div></fieldset>';
}
function countPicked() {
  const count = $('#picker-count');
  if (count) count.textContent = dialog.querySelectorAll('.picker-row input:checked').length+' selected';
}
function thresholdForm() {
  showDialog('Agent contact threshold','An agent is marked as not reporting when its last contact exceeds this threshold.',
    field('Hours',input('hours',data().threshold,'type="number" min="1" max="8760" step="1" required')),
    'Save threshold',async form=>{
      const threshold = Number(get(form,'hours'));
      if (!Number.isInteger(threshold)||threshold<1||threshold>8760) throw new Error('Enter a whole number between 1 and 8,760 hours.');
      await commit(d=>{d.threshold=threshold;},{title:'Contact threshold updated',detail:threshold+' hours'});
      return 'Contact threshold saved.';
    });
}
function guideForm(phase) {
  showDialog(guide[phase].title,'Record evidence, decisions or missing information.',
    field('Evidence',area('notes',data().guideNotes?.[phase],'maxlength="4000"'),'full'),'Save evidence',async form=>{
      await commit(d=>{d.guideNotes??={};d.guideNotes[phase]=get(form,'notes');},{title:'Phase evidence updated',detail:guide[phase].title});
      return 'Evidence saved.';
    });
}

function updateHostResults() {
  const current = $('#host-results');
  if (!current) return;
  current.outerHTML = hostTable(getHosts());
  const link = $('.filter-end [data-action="clear-filters"]');
  const canClear = Object.values(filters).some(Boolean)||searchQuery;
  if (link&&!canClear) link.remove();
  if (!link&&canClear) $('.filter-end').insertAdjacentHTML('beforeend',btn('Clear filters','clear-filters','close','subtle'));
}
document.addEventListener('click', event => {
  const nav = event.target.closest('[data-nav]');
  if (nav && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
    event.preventDefault();
    if (nav.hasAttribute('data-close-dialog')) dialog.close();
    go(nav.dataset.nav);
    $('#content').focus({preventScroll:true});
    return;
  }
  const button = event.target.closest('[data-action]');
  if (!button || button.disabled) return;
  const [action,a] = button.dataset.action.split(':');
  const d = data();
  const actions = {
    'mode':()=>{
      if (busy) return;
      agentContacts=null; contactCheckedAt=0; contactError='';
      demo = !demo;
      localStorage.setItem('patchplan-mode',demo?'demo':'live');
      go('overview');
      if (!demo&&!liveReady) load();
    },
    'all-hosts':()=>go('hosts'),
    'open-patches':()=>location.assign('/patches'),
    'hosts-with-incomplete-inventory':()=>location.assign('/patches?view=hosts&status=incomplete'),
    'reload':()=>load(),
    'refresh-contacts':()=>updateContacts(),
    'refresh-rollout':()=>refreshRolloutView(),
    'refresh-dashboard':()=>refreshDashboard(),
    'clear-filters':()=>{filters={};searchQuery='';hostPage=1;render();},
    'agent-filter':()=>go('agents',{agent:agentViewStates[Number(a)]}),
    'host-page':()=>{hostPage=Number(a);updateHostResults();},
    'history-page':()=>{historyPage=Number(a);render();},
    'agent-host':()=>{
      const host=d.hosts.find(item=>item.id===a);
      if (!host) return;
      go('hosts');
      hostForm(host);
    },
    'host-new':()=>hostForm(),
    'hosts-bulk':()=>bulkHostsForm(),
    'host':()=>hostForm(d.hosts.find(h=>h.id===a)),
    'inventory-scan':()=>queueInventoryScanForm(d.hosts.find(h=>h.id===a)),
    'remove-host':()=>removeHostForm(d.hosts.find(h=>h.id===a)),
    'force-removal':()=>forceRemovalForm(d.hosts.find(h=>h.id===a)),
    'import':()=>importForm(),
    'export':()=>downloadCsv(),
    'threshold':()=>thresholdForm(),
    'agent-install':()=>agentInstallationGuide(),
    'refresh-linux-command':()=>refreshLinuxCommand(button),
    'agent-update-all':()=>queueAllAgentUpdates(),
    'agent-update':()=>queueAgentUpdate(a,button.dataset.channel,button),
    'agent-token':()=>agentTokenForm(d.hosts.find(h=>h.id===a)),
    'guide-note':()=>guideForm(Number(a)),
    'close':()=>{if(!busy)dialog.close();},
    'pick-all':()=>pickVisible(true),
    'pick-none':()=>pickVisible(false)
  };
  actions[action]?.();
});
function pickVisible(checked) {
  dialog.querySelectorAll('.picker-row:not([hidden]) input:not(:disabled)').forEach(input=>{input.checked=checked;});
  countPicked();
}
document.addEventListener('input',event=>{
  const input = event.target;
  if (input.id==='host-search') {searchQuery=input.value;hostPage=1;updateHostResults();}
  if (input.id==='picker-search') {
    const query = input.value.toLowerCase().trim();
    dialog.querySelectorAll('.picker-row').forEach(row=>{row.hidden=!row.dataset.picker.includes(query);});
  }
});
document.addEventListener('change',async event=>{
  if (event.target.id==='rollout-filter') { rolloutFilter=event.target.value; render(); return; }
  const input = event.target;
  if (input.dataset.filter) {filters[input.dataset.filter]=input.value;hostPage=1;updateHostResults();}
  if (input.id==='group-by') {groupBy=input.value;hostPage=1;updateHostResults();}
  if (input.name==='target') countPicked();
  if (input.dataset.task) {
    const task = input.dataset.task, checked = input.checked;
    const [phase,index] = task.split('-').map(Number);
    input.disabled = true;
    try {
      await commit(d=>{d.guide=checked?[...new Set([...d.guide,task])]:d.guide.filter(t=>t!==task);},
        {title:checked?'Check completed':'Check reopened',detail:guide[phase].title+' · '+guide[phase].tasks[index]});
      render();
      document.querySelector('[data-task="'+task+'"]')?.focus({preventScroll:true});
    } catch (error) {
      input.checked=!checked;
      notify(error.message);
    } finally { input.disabled=false; }
  }
});
async function agentInstallationGuide() {
  if (!demo && securityInfo?.mode==='home') await refreshSecurity();
  const enterprise = securityInfo?.enterprise !== false;
  const intro = enterprise
    ? 'For an initial installation, an administrator creates a certificate-bound enrollment code in Manage token.'
    : 'For an initial installation, an administrator creates a token for the selected channel in Manage token.';
  const channels = ['linux','windows-update','winget'];
  if (!dialog.open) returnFocus = document.activeElement;
  onSubmit = null;
  dialog.innerHTML = '<header class="dialog-head"><div><h2 id="dialog-title" tabindex="-1">Install agent</h2><p>'+
    esc(intro)+'</p></div><button type="button" class="icon-btn" data-action="close" aria-label="Close">'+icon('close')+
    '</button></header><div class="dialog-body">'+
    '<p class="muted">For HTTPS installations, download the bootstrap script and run it on the registered host. It retrieves the agent from Patchplan.</p>'+
    channels.map(channel=>'<section class="agent-install-section"><h3>'+esc(channelName[channel])+'</h3>'+
      enrollmentInstructions(channel,enterprise)+'</section>').join('')+
    '<p class="muted">To update an existing Windows agent without changing its registration, download a fresh channel-specific Get-PatchplanAgent.ps1 from this page and run it with the same channel and -Update. The script retrieves the authenticated runtime bundle from this Patchplan server. For WinGet system mode, add -WinGetSystem. Run Windows Update and WinGet system updates in an elevated PowerShell; run per-user WinGet as the installed Windows user. Afterward, check Last contact on this page.</p></div>'+
    '<footer><button type="button" class="button" data-action="close">Close</button></footer>';
  if (!dialog.open) dialog.showModal();
  else $('#dialog-title').focus();
}

function linuxDownloadCommand(ticket, command) {
  const url = new URL('/api/schedule/agent-bootstrap/Get-PatchplanAgent.sh',window.location.origin);
  url.searchParams.set('ticket',ticket);
  return "wget -O Get-PatchplanAgent.sh '"+url.href+"' &&\n"+command;
}

async function refreshLinuxCommand(button) {
  const panel = button.closest('[data-linux-install]');
  const command = panel.querySelector('pre');
  const status = panel.querySelector('[role="status"]');
  button.disabled = true;
  try {
    const response = await fetch('/api/schedule/linux-bootstrap-ticket',{method:'POST'});
    const {ticket,message} = await response.json();
    if (!response.ok || !ticket) throw new Error(message || 'Could not refresh the download link.');
    command.textContent = linuxDownloadCommand(ticket,command.dataset.runCommand);
    status.textContent = 'New link ready. Copy the full command and run it within 15 minutes while signed in.';
  } catch (error) {
    status.textContent = error.message || 'Could not refresh the download link.';
  } finally { button.disabled = false; }
}

function enrollmentInstructions(channel, enterprise, alpine = false) {
  const agentOrigin = securityInfo?.agentOrigin || 'https://YOUR-AGENT-ORIGIN';
  const linux = channel==='linux';
  const http = agentOrigin.startsWith('http://');
  const program = linux ? 'Get-PatchplanAgent.sh' : 'Get-PatchplanAgent.ps1';
  const serverArgument = securityInfo?.agentOrigin && !http ? '' : " '"+agentOrigin+"'";
  const command = linux
    ? (alpine?'bash ':'sudo bash ')+(http?'install.sh --allow-http':program)+
      (enterprise?" --cert '<device certificate PEM>' --key '<private key PEM>'":'')+serverArgument
    : http ? ".\\Install-Runner.ps1 -Channel "+channel+" -Server '"+agentOrigin+"' -AllowHttp"
      : '.\\'+program+(serverArgument?' -Server'+serverArgument:'');
  const account = linux?'Run on the registered Linux host.':channel==='winget'?
    'Run as the Windows user who will use WinGet.':'Run in an elevated Windows PowerShell on the registered host.';
  const location = http ? ' Copy the complete '+(linux?'agents/linux':'agents/windows')+' directory from the release first.' : '';
  const bootstrap = '/api/schedule/agent-bootstrap'+(linux?'/'+program:'?channel='+encodeURIComponent(channel));
  const canDownload = !http && !demo && securityInfo?.role==='admin';
  const download = canDownload
    ? '<a class="button" href="'+esc(bootstrap)+'" download="'+esc(program)+'">Download '+esc(program)+'</a>' : '';
  const refreshLinux = canDownload && linux && !enterprise && window.location.protocol==='https:';
  const ticket = securityInfo?.linuxBootstrapTicket;
  const commandPanel = refreshLinux
    ? '<div data-linux-install><pre class="preline" data-run-command="'+esc(command)+'">'+
      esc(ticket?linuxDownloadCommand(ticket,command):command)+'</pre>'+
      btn('Refresh Linux command','refresh-linux-command','history')+
      '<p class="muted" role="status">Copy the full command and run it within 15 minutes while signed in. If the link expires, refresh the command here.</p></div>'
    : '<pre class="preline">'+esc(command)+'</pre>';
  const hint = !securityInfo?.agentOrigin?' Replace YOUR-AGENT-ORIGIN with your device gateway hostname.':'';
  const remoteSigned = !linux && !http
    ? '<details><summary>Windows blocked the downloaded script</summary>'+
      '<p class="muted">If RemoteSigned blocks this file, verify that it came from your Patchplan console and review it first. Then unblock this file from its download directory and retry. If your policy requires signed scripts, use a package signed by your organization.</p>'+
      '<pre class="preline">'+esc('Unblock-File -LiteralPath .\\Get-PatchplanAgent.ps1')+'</pre></details>' : '';
  const prerequisites = !linux ? '' : alpine ? alpinePrerequisites() :
    '<details><summary>Installing on Alpine Linux?</summary>'+alpinePrerequisites()+
    '<p>Run the installation command as root and omit <code>sudo</code>.</p></details>';
  const trivy = linux ? '<p class="muted">The Linux agent collects OS package evidence for central Trivy scans.</p>' : '';
  return prerequisites+'<p class="muted">'+esc(account+location+hint)+' Paste the credential only when prompted.</p>'+
    download+commandPanel+trivy+remoteSigned;
}

dialog.addEventListener('submit',async event=>{
  event.preventDefault();
  if (!onSubmit) return;
  const form = event.target, submit = form.querySelector('button[type="submit"]');
  submit.disabled = true;
  $('#form-error').textContent = '';
  try {
    const message = await onSubmit(new FormData(form));
    if (message?.token) {
      onSubmit = null;
      dialog.innerHTML = '<header class="dialog-head"><div><h2 id="dialog-title">'+(message.expires?'One-time enrollment code':'Agent token')+'</h2><p>'+
        (message.expires?'Enter this code on the matching device before '+esc(fmt(message.expires))+'.':'Save this token in the agent configuration. It is shown only once.')+'</p></div></header>'+
        '<div class="dialog-body">'+enrollmentInstructions(message.channel,Boolean(message.expires),message.alpine)+
        field(message.expires?'Enrollment code':'Token',input('token',message.token,'class="runner-token" readonly'))+'</div>'+
        '<footer><button type="button" class="button" data-action="close">Close</button></footer>';
      dialog.querySelector('[name="token"]').select();
      render();
    } else if (message?.alpineHost) {
      render();
      alpineHostSaved(message.alpineHost);
    } else {
      dialog.close();
      render();
      notify(message);
    }
  } catch (error) {
    $('#form-error').textContent = error.message || 'Could not save your changes.';
  } finally { submit.disabled=false; }
});
dialog.addEventListener('cancel',event=>{if(busy) event.preventDefault();});
dialog.addEventListener('close',()=>{if(returnFocus?.isConnected)returnFocus.focus();else $('#content').focus({preventScroll:true});});
window.addEventListener('popstate',()=>go(currentRoute()));
render();
load();

function bulkHostsForm() {
  const items = getHosts();
  if (!items.length) return notify('No matching hosts to update.');
  showDialog('Bulk edit hosts','Select hosts from the filtered results and specify the fields to change.',
    picker(items,[])+
    '<div class="form-grid">'+field('Rollout status',select('state',[['Keep existing',''],...states],''))+
    (demo ? field('Agent status',select('agent',[['Keep existing',''],...agents],''))+
      field('Last observed agent report',input('report','','type="datetime-local"')) : '')+
    field('Verified at',input('verified','','type="datetime-local"'))+
    field('Shared verification evidence',area('evidence','','maxlength="2000"'),true)+
    field('Error type',select('errorType',[['Keep existing',''],...errors],''))+
    field('Next action',input('next','','maxlength="200"'))+
    field('Error message',area('error','','maxlength="4000"'),true)+'</div>',
    'Save changes',async form=>{
      const selected=new Set(form.getAll('target'));
      if (!selected.size) throw new Error('Select at least one host.');
      const fields=Object.fromEntries(['state','agent','evidence','errorType','next','error'].map(key=>[key,get(form,key)]).filter(([,value])=>value));
      for (const [k,label] of [['report','The agent report time'],['verified','The verification time']]) {
        const value = readTime(get(form,k));
        if (value) {validateTime(value,label);fields[k]=value;}
      }
      if (!Object.keys(fields).length) throw new Error('Enter at least one change.');
      if (fields.agent==='Reporting'&&!fields.report) throw new Error('Enter when the agent last reported.');
      if (fields.state==='Verified') {
        validateTime(fields.verified,'The verification time');
        if (!fields.evidence) throw new Error('Enter verification evidence for the selected hosts.');
      }
      if (fields.state==='Failed'&&(!fields.errorType||!fields.error)) throw new Error('Enter an error type and message.');
      await commit(d=>{
        d.hosts=d.hosts.map(h=>selected.has(h.id)?{...h,...fields}:h);
      },{title:'Hosts updated',detail:selected.size+' hosts · '+[fields.state,fields.agent,fields.errorType].filter(Boolean).join(' · ')});
      return selected.size+' hosts updated.';
    });
  countPicked();
}

startAutoRefresh(async ()=>{
  if (demo || !liveReady || busy) return;
  const route = view;
  if (route==='overview') return refreshDashboard(true);
  if (route==='guide') return refreshRolloutView(true);
  if (route==='agents') await refreshContacts(true);
  else if (route==='hosts') await Promise.all([refreshRemovals(),refreshRollout()]);
  else return;
  if (demo || view!==route || busy || !canRefreshInBackground()) return;
  if (route==='agents') $('#content').innerHTML = agentView();
  else updateHostResults();
});
