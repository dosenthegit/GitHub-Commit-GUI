import { timeZone } from '/workspace-timezone.js';
import { canRefreshInBackground, startAutoRefresh } from './auto-refresh.js';
import { isDemoMode } from './model.js';
import { showPatchManagement, refreshPatchRows } from './patchhantering.js?v=2.0.98';

const $ = selector => document.querySelector(selector);
const escape = value => String(value ?? '').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const params = new URLSearchParams(location.search);
const demo = isDemoMode();
const hostsView = params => params.get('view')==='hosts' || params.get('vy')==='hostar';
let showHosts = hostsView(params);
const initialStatus = query => ({pending:'Updates available',incomplete:'Incomplete inventory'})[query.get('status')] ?? '';
const channelName = { linux:'Linux', 'windows-update':'Windows Update', winget:'WinGet' };
const statusLabel = {ok:'Completed',partial:'Partial results',error:'Inventory scan failed',unsupported:'Unsupported'};
const date = new Intl.DateTimeFormat('en-GB',{dateStyle:'short',timeStyle:'short',timeZone});
const sortText = (a,b) => a.localeCompare(b,'en');
const count = n => new Intl.NumberFormat('en-GB').format(n);
const fmt = value => value ? date.format(value) : '—';
const stale = (stamp, state, current) => current - stamp > (state === 'error' ? 3 : 12)*3600000;
const filter = {query:'',os:'',distribution:'',site:'',env:'',group:'',state:initialStatus(params),page:0};
let installingAll = false;
let info = null, activeHost = params.get('host') ?? '', loadId = 0, channel = '';
let repoSelection = null, repoQuery = '', repoPage = 0;
let installedQuery = '', installedFilter = '', installedPage = 0;
const comparisons = {
  current:{label:'Latest in repository',tone:'green'},
  different:{label:'Different version in repository',tone:'red'},
  unknown:{label:'Version comparison unavailable',tone:'neutral'}
};
const empty = text => '<div class="empty">'+escape(text)+'</div>';
const tag = (text,tone) => '<span class="tag '+tone+'"><i></i>'+escape(text)+'</span>';
const display = value => escape(value || '—');
const storage = bytes => bytes ? new Intl.NumberFormat('en-GB',{maximumFractionDigits:1}).format(bytes/1073741824)+' GiB' : '—';
const rowTime = snap => fmt(snap?.received);
const button = (label, action, value = '', disabled = false) => '<button type="button" class="button" data-action="'+action+'" value="'+escape(value)+'" '+(disabled?'disabled':'')+'>'+escape(label)+'</button>';
const panel = (title,description,body) => '<section class="panel space-top"><div class="panel-head"><div><h2>'+escape(title)+'</h2><p>'+escape(description)+'</p></div></div>'+body+'</section>';
function table(headers, rows) {
  return '<div class="table-wrap"><table><thead><tr>'+headers.map(title=>'<th scope="col">'+escape(title)+'</th>').join('')+'</tr></thead><tbody>'+rows+'</tbody></table></div>';
}
const cells = (values,rowClass='') => '<tr'+(rowClass?' class="'+rowClass+'"':'')+'>'+values.map(value=>'<td>'+value+'</td>').join('')+'</tr>';
const status = state => tag(statusLabel[state] ?? 'No inventory',state==='ok'?'green':state==='error'?'red':state==='partial'?'amber':'neutral');
const options = (label, values, active) => [[label,''],...values.map(v=>[v,v])].map(([caption, value])=>
  '<option value="'+escape(value)+'" '+(value===active?'selected':'')+'>'+escape(caption)+'</option>').join('');
const pager = (current,max,mode) => '<div class="table-foot"><span>Page '+(current+1)+' of '+max+'</span><div class="actions">'+
  button('Previous',mode,current-1,current<=0)+button('Next',mode,current+1,current+1>=max)+'</div></div>';

function inventoryState(snapshots, coverage, serverTime) {
  const reported=snapshots.filter(item=>item.received);
  if (!reported.length) return 'No report';
  if (coverage?.complete && coverage.status==='clear') return 'No updates reported';
  if (reported.some(item=>item.scanError || ['error','partial'].includes(item.update_state))) return 'Partial results or errors';
  if (reported.some(item=>stale(item.received,item.update_state,serverTime))) return 'Stale report';
  if (reported.every(item=>item.update_state==='unsupported')) return 'Unsupported';
  return 'Incomplete inventory';
}
function renderOverview() {
  const {hosts,snapshots,serverTime} = info;
  const byHost = Map.groupBy(snapshots,snap=>snap.host);
  const fields = [['Operating system','os'],['Distribution','distribution'],['Site','site'],['Environment','env'],['Host group','group']];
  const menus = fields.map(([label,key])=>'<select aria-label="'+label+'" data-filter="'+key+'">'+
    options(label,[...new Set(hosts.filter(host=>key!=='distribution'||!filter.os||host.os===filter.os).map(host=>host[key]).filter(Boolean))].sort(sortText),filter[key])+'</select>').join('');
  const toolbar = '<div class="filter-bar schedule-filters"><label class="search"><input type="search" id="inventory-query" aria-label="Search hosts" placeholder="Search hosts…" value="'+escape(filter.query)+'"></label>'+
    '<div class="filter-controls">'+menus+'<select aria-label="Patch status" data-filter="state">'+
    options('Patch status',['Incomplete inventory','Updates available','No updates reported','No report','Stale report','Partial results or errors','Unsupported'],filter.state)+'</select>'+'</div></div>';
  $('#inventory-content').innerHTML = panel('Hosts','A summary by host and agent channel. Open a host to view updates, package sources and system details.',toolbar+'<div id="inventory-table"></div>');
  renderHostRows(byHost, serverTime);
}

function renderHostRows(byHost = Map.groupBy(info.snapshots,s=>s.host), serverTime = info.serverTime) {
  const search = filter.query.toLocaleLowerCase('en').trim();
  const matches = info.hosts.filter(host=>{
    const snapshots = byHost.get(host.id) ?? [];
    const state = inventoryState(snapshots,info.coverage?.[host.id],serverTime);
    const hasUpdates = snapshots.some(scan=>['ok','partial'].includes(scan.update_state) && scan.total>0 && scan.active!==0 && scan.after_patch!==0 && !scan.scanError && !stale(scan.received,scan.update_state,serverTime));
    const matchStatus = filter.state==='Incomplete inventory' ? info.coverage?.[host.id]?.complete===false :
      filter.state==='Updates available' ? hasUpdates : filter.state===state;
    return (!filter.state||matchStatus)&&['os','distribution','site','env','group'].every(key=>!filter[key]||filter[key]===host[key])&&
      (!search||[host.name,host.site,host.env,host.group].join(' ').toLocaleLowerCase('en').includes(search));
  }).sort((a,b)=>sortText(a.name,b.name));
  const size=25,max=Math.max(1,Math.ceil(matches.length/size));
  filter.page=Math.min(filter.page,max-1);
  const rows=matches.slice(filter.page*size,(filter.page+1)*size).map(host=>{
    const snaps=byHost.get(host.id) ?? [];
    const detail = snaps.filter(snap=>snap.received).map(snap=>escape(channelName[snap.channel])+': '+
      (['ok','partial'].includes(snap.update_state)?count(snap.total)+(snap.update_state==='partial'?' identified':''):escape(statusLabel[snap.update_state]))+
      (snap.scanError || !snap.after_patch ? ' '+tag('From previous report','amber') :
        stale(snap.received,snap.update_state,serverTime)?' '+tag('Stale report','amber'):'')).join('<br>');
    const issues = info.coverage?.[host.id]?.issues ?? [];
    const coverageNotes = issues.map(issue=>'<small>'+escape(channelName[issue.channel] ?? issue.channel)+
      ' · '+escape(issue.reason)+'</small>').join('');
    return cells([
      '<a class="text-btn" href="/patches?host='+encodeURIComponent(host.id)+'" data-open="'+escape(host.id)+'">'+escape(host.name)+'</a>',
      display(host.os), display(host.site)+'<small>'+escape(host.env)+'</small>',display(host.group),
      (detail||tag('No report','neutral'))+coverageNotes,fmt(snaps[0]?.received)
    ]);
  }).join('');
  $('#inventory-table').innerHTML=rows?table(['Host','OS','Site / environment','Host group','Available patches','Last scan'],rows)+pager(filter.page,max,'host-page'):
    empty(info.hosts.length?'No hosts match the filters.':'Add a host and register a current Patchplan agent.');
}

function renderDetail() {
  const {host,snapshots,serverTime}=info;
  const channels = snapshots.map(snap=>snap.channel);
  if (!channels.includes(channel)) channel=channels[0] ?? '';
  const shown = snapshots.find(snap=>snap.channel===channel);
  if (!shown) {
    $('#inventory-content').innerHTML = panel(host.name,'No inventory received',empty(demo?'This sample host has no agent report.':'Updates and system details appear after the first scan. Update the agent if it is running an older version.'));
    return;
  }
  const system = shown.system ?? {};
  const current = demo ? !stale(shown.received,shown.updateState,serverTime) && shown.updateState==='ok' :
    info.channels?.some(item=>item.id===channel && item.current);
  const facts = [
    ['Reported hostname',display(system.hostname)],['Operating system',display([system.os,system.version].filter(Boolean).join(' · '))],
    ['Kernel / build',display(system.kernel)],['Architecture',display(system.arch)],['CPU',display(system.cpu)+(system.cores?' · '+count(system.cores)+' logical cores':'')],
    ['RAM',storage(system.ram)],['System disk',system.diskTotal?display(system.diskName)+' · '+(system.diskFree?storage(system.diskFree):'0 GiB')+' free of '+storage(system.diskTotal):'—'],
    ['Last boot',fmt(system.boot)],['IP addresses',display((system.ips ?? []).join(', '))]
  ];
  const channelControl = '<label class="field"><span>Agent channel</span><select id="inventory-channel">'+channels.map(key=>
    '<option value="'+escape(key)+'" '+(key===channel?'selected':'')+'>'+escape(channelName[key]??key)+'</option>').join('')+'</select></label>';
  const scanNotes=[...(shown.notes ?? [])];
  if (shown.scanRequested!=null || shown.scanOfferedAt!=null) scanNotes.unshift(
    (shown.scanRequested!=null?'Inventory scan queued since '+fmt(shown.scanRequested)+'. ':'')+
    (shown.scanStartedAt!=null?'Scan started at '+fmt(shown.scanStartedAt)+'; awaiting report.':
      shown.scanOfferedAt!=null?'Offered to agent at '+fmt(shown.scanOfferedAt)+'.':
      info.channels?.find(item=>item.id===channel)?.lastContact>shown.scanRequested?' The agent has contacted Patchplan since the request; inventory is still pending.':''));
  if (shown.scanError) scanNotes.unshift('Latest inventory scan failed · '+fmt(shown.scanErrorAt)+' · '+shown.scanError);
  const notes = scanNotes.length ? '<ul class="inventory-notes">'+scanNotes.map(note=>'<li>'+escape(note)+'</li>').join('')+'</ul>' : '';
  const packageIndex = packagesByRepo(shown);
  const repos = (shown.repos ?? []).map((repo,index)=>{
    const packages = packageIndex.get(index) ?? [];
    return cells([display(repo.name),display(repo.kind),display(repo.address),display(repo.suite),display(repo.status),
      packages.length ? count(packages.length) : '—', button('View packages','open-repo',index)]);
  }).join('');
  $('#inventory-content').innerHTML = panel(host.name,[host.os,host.site,host.env,host.group].filter(Boolean).join(' · '),
    '<div class="inventory-meta">'+channelControl+'<div><b>Last scan</b><p>'+rowTime(shown)+'</p></div>'+
    (!demo && info.canRequestScan && info.rebootRequired ?
      '<a class="button reboot-warning" href="/schedules?reboot='+encodeURIComponent(host.id)+'">Restart host</a>' : '')+
    (info.canRequestScan ? button(shown.scanRequested?'Queue inventory scan again':'Queue inventory scan','request-scan',channel) : '')+
    (!demo && info.canRequestScan && Object.hasOwn(channelName,channel) ?
      button('Install all updates on this host','install-all',channel,installingAll) : '')+
    '<a class="button" href="/patches?'+new URLSearchParams({target:host.id,channel}).toString().replaceAll('&','&amp;')+'">View reported patches</a>'+
    (shown.scanError?tag('Scan failed','red'):shown.updateState==='ok'&&current?
      tag(count(shown.total)+' updates reported',shown.total?'amber':'green'):
      shown.total>0?tag('Updates reported · '+(shown.updateState==='partial'?'partial inventory':'previous report'),'amber'):
      shown.updateState==='ok'?tag('Current inventory required','amber'):status(shown.updateState))+(shown.truncated?tag('Limited report','amber'):'')+
    (stale(shown.received,shown.updateState,serverTime)?tag('Stale report','amber'):'')+'</div>'+
    '<dl class="details inventory-details">'+facts.map(([label,value])=>'<div><dt>'+escape(label)+'</dt><dd>'+value+'</dd></div>').join('')+'</dl>'+notes)+
    installedPanel(shown)+
    panel('Package and update sources','Select a source to see its matching packages and versions.', '<div class="filter-bar">'+status(shown.repoState)+
      (shown.repoPackages ? button('All inventoried packages','open-repo','all') : '')+'</div>'+
      (repos ? table(['Source','Type','Address','Suite / ID','Status','Matched packages',''],repos) : empty('The agent reported no sources.'))+
      '<div id="repository-packages"></div>');
  renderInstalledRows();
  renderRepository();
}

function installedData(snapshot) {
  if (snapshot.installedPackages) return snapshot.installedPackages;
  if (!snapshot.repoPackages) return null;
  return {...snapshot.repoPackages, rows:snapshot.repoPackages.rows.filter(item=>item.installed)};
}

const noUpgradeOffered = {label:'No upgrade offered',tone:'green'};

function hasClearWinGetScan(snapshot, serverTime) {
  return snapshot.channel==='winget' && snapshot.updateState==='ok' &&
    snapshot.total===0 && snapshot.updates.length===0 &&
    !stale(snapshot.received,snapshot.updateState,serverTime);
}

function installedComparison(row, clearWinGetScan) {
  const reported = Object.hasOwn(comparisons,row.comparison) ? row.comparison : 'unknown';
  return reported==='unknown' && clearWinGetScan && !row.latest && row.installed && !/^unknown$/i.test(row.installed)
    ? 'noUpgrade' : reported;
}

function installedPanel(snapshot) {
  const title = snapshot.channel==='windows-update'?'Installed Windows updates':snapshot.channel==='winget'?'Installed applications':'Installed packages';
  const note = snapshot.channel==='windows-update'?'The replacement column is populated when Windows Update explicitly links a superseding update.':
    snapshot.channel==='winget'?'WinGet reports applicable upgrades. A green “No upgrade offered” status indicates that the current scan found none.':
    'The installed version is compared with the latest version verified in the host sources.';
  const data = installedData(snapshot);
  const clearWinGetScan = hasClearWinGetScan(snapshot,info.serverTime);
  const states = snapshot.channel==='winget' ? {...comparisons,noUpgrade:noUpgradeOffered} : comparisons;
  const badge = data?.state==='partial' && clearWinGetScan && data.total===data.rows.length
    ? tag('No upgrades offered','green') : data && data.state!=='ok' ? status(data.state) : '';
  const filters = '<div class="filter-bar schedule-filters"><label class="search"><input id="installed-query" type="search" placeholder="Search installed packages…" aria-label="Search installed packages" value="'+escape(installedQuery)+'"></label>'+
    '<select id="installed-filter" aria-label="Version status">'+[['','All versions'],...Object.entries(states).map(([key,row])=>[key,row.label])]
      .map(([key,label])=>'<option value="'+key+'" '+(installedFilter===key?'selected':'')+'>'+escape(label)+'</option>').join('')+'</select>'+
    badge+'</div>';
  const partial = data && data.total > data.rows.length ?
    '<p class="inventory-notes">'+count(data.rows.length)+' of '+count(data.total)+' packages have names and versions in the report.</p>' : '';
  const pending = !snapshot.packageComparison ?
    '<p class="inventory-notes">Update the agent to collect the latest available versions from the source.</p>' : '';
  return panel(title,note,filters+partial+pending+'<div id="installed-rows"></div>');
}

function renderInstalledRows() {
  const snapshot=info.snapshots.find(snap=>snap.channel===channel);
  const data=installedData(snapshot);
  const section=$('#installed-rows');
  if (!section) return;
  if (!data || !data.rows.length) {
    section.innerHTML=empty(!data?'The inventory does not include installed package data.':
      data.state==='error'?'The agent could not read installed packages.':'No installed packages were reported by this channel.');
    return;
  }
  const query=installedQuery.toLocaleLowerCase('en').trim();
  const clearWinGetScan=hasClearWinGetScan(snapshot,info.serverTime);
  const match=record=>installedComparison(record,clearWinGetScan);
  const order={different:0,current:1,noUpgrade:1,unknown:2};
  const rows=data.rows.filter(row=>(!installedFilter||match(row)===installedFilter)&&
    (!query||[row.id,row.name,row.installed,row.latest,row.latestSource].join(' ').toLocaleLowerCase('en').includes(query)))
    .sort((a,b)=>order[match(a)]-order[match(b)]||sortText(a.name,b.name));
  const size=30,max=Math.max(1,Math.ceil(rows.length/size));
  installedPage=Math.min(installedPage,max-1);
  const html=rows.slice(installedPage*size,(installedPage+1)*size).map(row=>{
    const key=match(row);
    const {label,tone}=key==='noUpgrade'?noUpgradeOffered:comparisons[key];
    const ids = [row.id,row.name].filter(Boolean);
    const offer = (snapshot.updates ?? []).find(update=>ids.includes(update.id) || ids.includes(update.name)) ??
      (snapshot.updates ?? []).find(update=>update.current===row.installed &&
        ids.some(id=>id.includes(':') && id.split(':')[0]===update.id));
    const repo = snapshot.repoPackages?.rows?.find(pkg=>pkg.comparison==='different' && ids.includes(pkg.name));
    const patch = offer ? (offer.id || offer.name) : repo?.name;
    const labelHtml = patch ? '<a class="text-btn" href="/patches?'+escape(new URLSearchParams({
      target:info.host.id,channel,patch,q:patch
    }).toString())+'">'+display(row.name)+'</a>' : '<b>'+display(row.name)+'</b>';
    return cells([labelHtml+(row.id&&row.id!==row.name&&row.id!==row.installed?'<small>'+display(row.id)+'</small>':''),
      display(row.installed),display(row.latest),display(row.latestSource),tag(label,tone)],'installed-'+key);
  }).join('');
  section.innerHTML=html?table(['Package / update',snapshot.channel==='windows-update'?'Installed KB':'Installed version',
    snapshot.channel==='windows-update'?'Offered replacement':'Latest version in source','Source','Status'],html)+pager(installedPage,max,'installed-page'):
    empty('No installed packages match the filters.');
}

function packagesByRepo(snapshot) {
  const groups = new Map();
  if (snapshot.repoPackages) {
    for (const row of snapshot.repoPackages.rows) {
      for (const index of new Set([...row.installedRepos,...row.updateRepos])) {
        if (!groups.has(index)) groups.set(index,[]);
        groups.get(index).push({...row, inSource: row.installedRepos.includes(index), offered: row.updateRepos.includes(index)});
      }
    }
    return groups;
  }
  for (const [index, repo] of snapshot.repos.entries()) {
    if (!['DNF','WinGet'].includes(repo.kind)) continue;
    groups.set(index,snapshot.updates.filter(row=>row.source && row.source === (repo.kind==='DNF'?repo.suite:repo.name))
      .map(row=>({name:row.id || row.name, installed:row.current, candidate:row.candidate, offered:true})));
  }
  return groups;
}

function renderRepository() {
  const section = $('#repository-packages');
  if (repoSelection === null) { section.innerHTML=''; return; }
  const snapshot = info.snapshots.find(snap=>snap.channel===channel);
  const repo = snapshot.repos[repoSelection];
  const all = repoSelection==='all';
  if (!all && !repo) { section.innerHTML=''; return; }
  const data = snapshot.repoPackages;
  const title = all ? 'All inventoried packages' : [repo.name, repo.suite].filter(Boolean).join(' · ');
  const note = data
    ? 'Matches use package versions in the APT index. An installed version may be available from several sources.'
    : 'Lists updates the agent could associate with the selected source.';
  section.innerHTML='<section class="repo-package-panel" tabindex="-1" aria-label="'+escape(title)+'"><div class="panel-head"><div><h2>'+display(title)+
    '</h2><p>'+escape(note)+'</p></div>'+button('Close package list','close-repo')+'</div>'+
    '<div class="filter-bar"><label class="search"><input id="repo-query" type="search" placeholder="Search packages…" aria-label="Search packages in this source" value="'+escape(repoQuery)+'"></label>'+
    (data && data.state !== 'ok' ? status(data.state) : '')+(data && data.total > data.rows.length ?
      '<span class="muted">'+count(data.rows.length)+' of '+count(data.total)+' packages inventoried</span>' : '')+'</div>'+
    '<div id="repository-package-table"></div></section>';
  renderRepositoryRows();
}

function renderRepositoryRows() {
  const snapshot=info.snapshots.find(snap=>snap.channel===channel);
  const all=repoSelection==='all', data=snapshot.repoPackages;
  const rows=all ? (data?.rows ?? []).map(row=>({...row,offered:row.updateRepos.length > 0})) :
    (packagesByRepo(snapshot).get(repoSelection) ?? []);
  const search=repoQuery.trim().toLocaleLowerCase('en');
  const matches=rows.filter(row=>!search||[row.name,row.installed,row.candidate].join(' ').toLocaleLowerCase('en').includes(search))
    .sort((a,b)=>Number(b.offered)-Number(a.offered)||sortText(a.name,b.name));
  const size=30, max=Math.max(1,Math.ceil(matches.length/size));
  repoPage=Math.min(repoPage,max-1);
  const shown=matches.slice(repoPage*size,(repoPage+1)*size).map(row=>cells(['<b>'+display(row.name)+'</b>',display(row.installed),
    display(row.offered?row.candidate:''),[row.offered?tag('Update available','amber'):'',
      !all&&row.inSource?tag('Installed version is available in this source','green'):''].filter(Boolean).join(' ')||'—'])).join('');
  const missing = snapshot.channel==='linux' && snapshot.repos[repoSelection]?.kind==='APT' && !data
    ? 'Update the Linux agent and wait for its first package report.' : data?.state==='error'
    ? 'The agent could not read the package list.' : 'The report could not associate any packages with this source.';
  $('#repository-package-table').innerHTML=shown?table(['Package name','Installed version','Available version','Match'],shown)+pager(repoPage,max,'repo-page'):
    empty(rows.length?'No packages match the search.':missing);
}

async function load(background = false) {
  const current=++loadId;
  if (!background) $('#inventory-alert').textContent='Loading agent reports…';
  try {
    const response=await fetch((demo?'/api/demo/inventory':'/api/schedule/inventory')+(activeHost?'?host='+encodeURIComponent(activeHost):''));
    const body=await response.json();
    if (!response.ok) throw new Error(body.message || 'Could not load inventory.');
    if (loadId!==current || background && !canRefreshInBackground()) return;
    info=body;
    const currentTab = activeHost || showHosts ? '#package-host-view' : '#patch-view';
    $('#package-host-view').textContent = activeHost ? 'Return to all hosts and packages' : 'Hosts and installed packages';
    for (const selector of ['#patch-view','#package-host-view']) {
      const link=$(selector);
      link.classList.toggle('primary',selector===currentTab);
      if (selector===currentTab) link.setAttribute('aria-current','page');
      else link.removeAttribute('aria-current');
    }
    if (activeHost) renderDetail();
    else if (showHosts) renderOverview();
    else showPatchManagement($('#inventory-content'),info.hosts);
    $('#inventory-alert').textContent='';
  } catch (error) {
    if (!background && loadId===current) $('#inventory-alert').textContent=error.message || 'Could not load inventory.';
  }
}
function go(host) {
  activeHost=host; showHosts=!host; channel=''; repoSelection=null; installedQuery=''; installedFilter=''; installedPage=0;
  history.pushState(null,'','/patches'+(host?'?host='+encodeURIComponent(host):'?view=hosts'));
  load();
  window.scrollTo(0,0);
}
document.addEventListener('click',event=>{
  const control=event.target.closest('button,a');
  if (!control||control.disabled) return;
  if (control.dataset.action==='install-all') {
    if (installingAll) return;
    const host=info.host, modal=$('#install-dialog'), channels=info.channels ?? [];
    modal.innerHTML='<form><header class="dialog-head"><h2>Install updates · '+escape(host.name)+'</h2></header><div class="dialog-body">'+
      channels.map(c=>'<label class="picker-row"><input type="checkbox" name="channel" value="'+escape(c.id)+'" '+(c.current && c.offers?'checked':'disabled')+'>'+escape(channelName[c.id])+' · '+(c.current?count(c.offers)+' updates':'Current complete scan required')+'</label>').join('')+
      '<p class="form-error" role="alert"></p></div><footer><button type="button" class="button">Cancel</button><button class="button primary">Queue updates</button></footer></form>';
    const form=modal.querySelector('form'), requestId=crypto.randomUUID?.() ?? Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
    form.querySelector('[type=button]').onclick=()=>modal.close();
    form.onsubmit=async event=>{
      event.preventDefault();
      const selected=new FormData(form).getAll('channel');
      if (!selected.length || installingAll) return;
      installingAll=true; form.inert=true;
      try {
        const response=await fetch('/api/schedule/install-all',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({host:host.id,channels:selected,confirmed:true,requestId})});
        if (!response.ok) throw new Error((await response.json()).message);
        location.assign('/schedules');
      } catch(error) {form.querySelector('[role=alert]').textContent=error.message;}
      finally {installingAll=false; form.inert=false;}
    };
    modal.showModal();
  }
  if (control.dataset.action==='request-scan') {
    const host=activeHost, selectedChannel=control.value;
    control.disabled=true;
    fetch('/api/schedule/inventory/rescan',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({host,channel:selectedChannel})}).then(async response=>{
      if (!response.ok) throw new Error((await response.json()).message || 'Could not queue an inventory scan.');
      if (host===activeHost && selectedChannel===channel) {
        await load();
        $('#inventory-alert').textContent=(shown.scanRequested?'Inventory scan request refreshed.':'Inventory scan queued.')+
          ' The agent will run it on its next contact.';
      }
    }).catch(error=>{ if (control.isConnected) { control.disabled=false; $('#inventory-alert').textContent=error.message; } });
  }
  if (control.id==='refresh-inventory') load();
  if (control.id==='open-live-inventory') {
    localStorage.setItem('patchplan-mode','live');
    location.assign('/patches');
  }
  if ((control.id==='package-host-view' && activeHost) || control.dataset.open) {
    if (event.ctrlKey||event.metaKey||event.shiftKey||event.altKey) return;
    event.preventDefault();
    go(control.dataset.open ?? '');
  }
  if (control.dataset.action==='host-page') { filter.page=Number(control.value); renderHostRows(); }
  if (control.dataset.action==='open-repo') {
    repoSelection=control.value==='all'?'all':Number(control.value); repoQuery=''; repoPage=0; renderRepository();
    $('#repository-packages section').focus();
  }
  if (control.dataset.action==='close-repo') {
    const opener = [...document.querySelectorAll('[data-action="open-repo"]')].find(item=>item.value===String(repoSelection));
    repoSelection=null; renderRepository(); opener?.focus();
  }
  if (control.dataset.action==='repo-page') { repoPage=Number(control.value); renderRepositoryRows(); }
  if (control.dataset.action==='installed-page') { installedPage=Number(control.value); renderInstalledRows(); }
});
document.addEventListener('input',event=>{
  const input=event.target;
  if (input.id==='inventory-query') { filter.query=input.value; filter.page=0; renderHostRows(); }
  if (input.id==='installed-query') { installedQuery=input.value; installedPage=0; renderInstalledRows(); }
  if (input.id==='repo-query') { repoQuery=input.value; repoPage=0; renderRepositoryRows(); }
});
document.addEventListener('change',event=>{
  const input=event.target;
  if (input.dataset.filter) { const key=input.dataset.filter;
    filter[key]=input.value;
    filter.page=0;
    if (key==='os') {
      if (!info.hosts.some(host=>(!filter.os || host.os===filter.os) && host.distribution===filter.distribution)) filter.distribution='';
      renderOverview();
      $('[data-filter="os"]').focus();
    } else renderHostRows(); }
  if (input.id==='inventory-channel') { channel=input.value; repoSelection=null; installedQuery=''; installedFilter=''; installedPage=0; renderDetail(); $('#inventory-channel').focus(); }
  if (input.id==='installed-filter') { installedFilter=input.value; installedPage=0; renderInstalledRows(); }
});
window.addEventListener('popstate',()=>{const state=new URLSearchParams(location.search);activeHost=state.get('host')??'';showHosts=hostsView(state);filter.state=initialStatus(state);filter.page=0;repoSelection=null;installedQuery='';installedFilter='';installedPage=0;load();});
if (demo) {
  $('#workspace-mode').textContent='Sample data';
  $('#demo-inventory-banner').hidden=false;
}
load();

if (!demo) startAutoRefresh(()=>!activeHost && !showHosts && info ? refreshPatchRows() : load(true));
