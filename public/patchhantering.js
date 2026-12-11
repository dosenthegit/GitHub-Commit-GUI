import { timeZone } from '/workspace-timezone.js';
import { canRefreshInBackground } from './auto-refresh.js';
import { id, isDemoMode } from './model.js';

const e = value => String(value ?? '').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const demo = isDemoMode();
const channels = {linux:'Linux','windows-update':'Windows Update',winget:'WinGet'};
const fields = [['os','Operating system'],['distribution','Distribution'],['host','Host'],['group','Host group'],['site','Site'],['env','Environment'],['channel','Agent channel']];
const format = new Intl.DateTimeFormat('en-GB',{dateStyle:'short',timeStyle:'short',timeZone});
const display = value => e(value || '—');
const options = rows => rows.map(([value,label])=>'<option value="'+e(value)+'">'+e(label)+'</option>').join('');
const button = (label, action, attrs = '') => '<button class="button" type="button" data-patch-action="'+action+'" '+attrs+'>'+e(label)+'</button>';
const number = new Intl.NumberFormat('en-GB');
const count = n => number.format(n);
const tag = (label, tone) => '<span class="tag '+tone+'"><i></i>'+e(label)+'</span>';
const sortText = (a,b) => a.localeCompare(b,'en');
const title = (header,info) => '<div class="panel-head"><div><h2>'+e(header)+'</h2><p>'+e(info)+'</p></div></div>';
const table = (labels,rows) => '<div class="table-wrap"><table><thead><tr>'+labels.map(label=>'<th scope="col">'+e(label)+'</th>').join('')+
  '</tr></thead><tbody>'+rows+'</tbody></table></div>';

let context, distributionHosts = [], active, readCount = 0, targetRead = 0, searchTimer, request;
let page = 0;
async function exceptionRequest(body) {
  const response=await fetch('/api/schedule/exceptions',body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
  const data=await response.json();
  if (!response.ok) throw new Error(data.message || 'Could not load patch exceptions.');
  return data;
}
async function loadExceptions() {
  const panel=$('#package-exceptions');
  if (!panel) return;
  try {
    const data=await exceptionRequest();
    panel.innerHTML='<summary>Active package exceptions ('+count(data.rows.length)+')</summary>'+
      (data.rows.length?table(['Package','Channel','Host group','Until','Reason',''],data.rows.map((r,i)=>
        '<tr><td>'+display(r.package)+'</td><td>'+display(channels[r.channel])+'</td><td>'+display(r.host_group)+'</td><td>'+format.format(r.expires)+'</td><td>'+display(r.reason)+'</td><td>'+
        (data.canManage?'<button type="button" class="button" data-remove="'+i+'">End exception</button>':'')+'</td></tr>').join('')):'<p>No active exceptions.</p>');
    panel.onclick=async event=>{
      const control=event.target.closest('[data-remove]');
      if (!control) return;
      const r=data.rows[Number(control.dataset.remove)];
      if (!confirm('End the exception for '+r.package+' in '+r.host_group+'?')) return;
      try { await exceptionRequest({channel:r.channel,package:r.package,group:r.host_group,remove:true}); await loadExceptions(); }
      catch(error) { $('#patch-list-status').textContent=error.message; }
    };
  } catch(error) {panel.textContent=error.message;}
}
const filter = {q:'',os:'',distribution:'',host:'',group:'',site:'',env:'',channel:'',security:'',state:'',sort:'package'};
const initial = new URLSearchParams(location.search);
filter.q = initial.get('q') ?? '';
filter.host = initial.get('target') ?? '';
filter.channel = initial.get('channel') ?? '';
let linkedPackage = initial.get('patch');
const dialog = document.querySelector('#patch-dialog');
const $ = selector => context.querySelector(selector);
const $d = selector => dialog.querySelector(selector);

async function api(suffix, params, body) {
  if (demo && body) throw new Error('Demo data is read-only.');
  const url = (demo?'/api/demo/patches':'/api/schedule/patches')+suffix+(params ? '?'+new URLSearchParams(params) : '');
  const response = await fetch(url,body ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)} : {});
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.message || 'Could not load or save the patch job.');
  return payload;
}

function filterOptions(key, hosts) {
  if (key==='host') return [...hosts].sort((a,b)=>sortText(a.name,b.name)).map(h=>[h.id,[h.name,h.site,h.env].filter(Boolean).join(' · ')]);
  if (key==='distribution') return [...new Set(hosts.map(host=>host.distribution).filter(Boolean))].sort(sortText).map(value=>[value,value]);
  if (key==='channel') return Object.entries(channels);
  return [...new Set(hosts.map(host=>host[key]).filter(Boolean))].sort(sortText).map(value=>[value,value]);
}

export function showPatchManagement(container, hosts) {
  context=container;
  distributionHosts=hosts;
  container.innerHTML = '<section class="panel space-top">'+title('Reported patches','Browse package-manager update offers and other reported version differences.')+
    '<div class="filter-bar schedule-filters"><label class="search"><input id="patch-list-query" type="search" placeholder="Search by package or KB…" aria-label="Search patches"></label>'+
    '<div class="filter-controls">'+fields.map(([key,label])=>'<select aria-label="'+label+'" data-patch-filter="'+key+'">'+
      options([['',label],...filterOptions(key,hosts)])+'</select>').join('')+
    '<select aria-label="Patch status" data-patch-filter="state">'+options([['','All patch statuses'],
      ['offered','Reported updates'],['repository','Repository version differences']])+'</select>'+
    '<select aria-label="Sort patches" data-patch-filter="sort">'+options([['package','Sort by package'],['os','Operating system'],['host','First host'],['group','First host group'],['hosts','Most hosts'],['security','Security updates first'],['recent','Most recently reported']])+'</select>'+
    '<label class="check-inline"><input type="checkbox" data-patch-filter="security"> Security updates only</label></div></div>'+
    '<p class="scheduler-message inventory-notes" id="patch-list-status" role="status"></p><div id="patch-list-rows"></div></section>';
  $('#patch-list-query').value=filter.q;
  container.querySelectorAll('[data-patch-filter]').forEach(control=>{
    if (control.type==='checkbox') control.checked=filter[control.dataset.patchFilter]==='1';
    else {
      control.value=filter[control.dataset.patchFilter];
      if (control.selectedIndex===-1) { control.selectedIndex=0; filter[control.dataset.patchFilter]=control.value; }
    }
  });
  if (!demo) {
    container.insertAdjacentHTML('beforeend','<details class="panel space-top" id="package-exceptions"><summary>Active package exceptions</summary></details>');
    loadExceptions();
  }
  syncDistributionFilter();
  loadPatches();
}

function syncDistributionFilter() {
  const control = $('[data-patch-filter="distribution"]');
  const family = filter.os || (filter.channel==='linux' ? 'Linux' : filter.channel ? 'Windows' : '');
  const choices = filterOptions('distribution',distributionHosts.filter(host=>!family || host.os===family));
  if (!choices.some(([value])=>value===filter.distribution)) filter.distribution='';
  control.innerHTML=options([['','Distribution'],...choices]);
  control.value=filter.distribution;
}

export function refreshPatchRows() {
  if (!context?.querySelector('#patch-list-rows:not([inert])') ||
      context.querySelector('[data-patch-action="targets"]:disabled')) return;
  return loadPatches(true);
}

async function loadPatches(background = false) {
  const attempt = ++readCount;
  if (!background) ++targetRead;
  const targetSequence = targetRead;
  const rows = $('#patch-list-rows'), message = $('#patch-list-status');
  if (!rows || !message) return;
  if (!background) {
    message.textContent='Loading reported patches…';
    rows.inert = true;
  }
  try {
    const data = await api('',{...filter,page});
    if (attempt!==readCount || !rows.isConnected || background &&
        (targetSequence!==targetRead || !canRefreshInBackground())) return;
    page=data.page;
    active=data.rows;
    const max=Math.max(1,Math.ceil(data.total/40));
    message.textContent=data.total ? count(data.total)+' packages match the filters.' : '';
    rows.innerHTML = active.length ? table(['Package / KB','OS / agent channel','Hosts','Patch status','Last scanned',''],
      active.map((patch,i)=>'<tr><td><b>'+display(patch.display_name)+'</b>'+
        (patch.package!==patch.display_name?'<small>'+display(patch.package)+'</small>':'')+'</td><td>'+display(patch.os)+'<small>'+display(channels[patch.channel])+'</small>'+
        '</td><td>'+count(patch.host_count)+'</td><td>'+([patch.offered_hosts?tag('Update reported · '+patch.offered_hosts,'green'):'',
          patch.repository_hosts?tag('Version difference · '+patch.repository_hosts,'amber'):'',patch.security?tag('Security','amber'):'',
          patch.reboot?tag('May require a restart','neutral'):''].filter(Boolean).join(' ')||'—')+
        '</td><td>'+format.format(patch.last_report)+'</td><td>'+button(patch.offered_hosts?'Select hosts':'View hosts','targets','value="'+i+'"')+'</td></tr>').join(''))+
      '<div class="table-foot"><span>Page '+(page+1)+' of '+max+'</span><div class="actions">'+
      button('Previous','page','value="'+(page-1)+'" '+(page<1?'disabled':''))+
      button('Next','page','value="'+(page+1)+'" '+(page+1>=max?'disabled':''))+'</div></div>' :
      '<div class="empty">'+(Object.entries(filter).some(([key,value])=>key!=='sort'&&value)?
        (initial.has('advisory')?'No update currently offered for this package.':'No reported patches or version differences match the filters.'):'Host reports contain no offered patches or repository version differences.')+'</div>';
    rows.inert=false;
    if (!background && linkedPackage) {
      const index = active.findIndex(patch=>patch.package===linkedPackage && patch.channel===filter.channel);
      linkedPackage=null;
      if (index>=0) await openTargets(active[index],rows.querySelector('[data-patch-action="targets"][value="'+index+'"]'));
      else message.textContent='This package is no longer available for the selected host and channel.';
    }

  } catch(error) {
    if (!background && attempt===readCount && rows.isConnected) { rows.innerHTML=''; message.textContent=error.message; }
  }
}

async function openTargets(patch, opener) {
  const attempt=++targetRead;
  const currentFilter={...filter};
  const message=$('#patch-list-status');
  message.textContent='Loading hosts for '+patch.package+'…';
  opener.disabled=true;
  try {
    const {hosts} = await api('/hosts',{...currentFilter,package:patch.package,channel:patch.channel});
    if (attempt!==targetRead || !opener.isConnected) return;
    message.textContent='';
    request={patch,distribution:currentFilter.distribution,hosts:new Map(hosts.map(host=>[host.host,host])),requestId:demo?null:id(),opener};
    const canSchedule = hosts.some(host=>host.selectable);
    const lines=hosts.map(host=>'<tr><td><input type="checkbox" name="patch-host" value="'+e(host.host)+'" '+
      'aria-label="'+e('Select '+[host.name,host.site,host.env].filter(Boolean).join(' · '))+'" '+(host.selectable?'':'disabled')+'></td>'+
      '<td><b>'+display(host.name)+'</b><small>'+e([host.os,host.site,host.env,host.group].filter(Boolean).join(' · '))+'</small></td>'+
      '<td>'+display(host.installed)+'</td><td>'+display(host.version)+(host.source?'<small>'+display(host.source)+'</small>':'')+'</td>'+
      '<td>'+e(host.reason || (host.reboot?'May require a restart':''))+(host.category?'<small>'+display(host.category)+'</small>':'')+(host.candidate?'<small>APT candidate: '+display(host.candidate)+'</small>':'')+'</td></tr>').join('');
    dialog.innerHTML = '<form id="patch-job"><header class="dialog-head"><div><h2 id="patch-dialog-heading">'+display(patch.package)+'</h2><p>'+
      e(channels[patch.channel] || patch.channel)+(canSchedule?(demo?' · host selection preview.':' · select hosts and a start time.'):' · details for each host.')+'</p></div></header><div class="dialog-body">'+
      (canSchedule?'<div class="actions">'+button('Select all eligible','select-all')+button('Clear selection','clear-selection')+'<span id="patch-selected" class="muted" role="status"></span></div>':'')+
      (lines?table(['Select','Host','Installed','Reported version','Information'],lines):'<div class="empty">No hosts match the filters anymore.</div>')+
      (canSchedule&&!demo?'<div class="form-grid schedule-filters"><label class="field"><span>Start</span><select name="when"><option value="now">Now</option>'+
        '<option value="scheduled">Scheduled time</option></select></label>'+
        '<label class="field" id="patch-wall" hidden><span>Start time ('+timeZone+')</span><input type="datetime-local" name="wall" disabled></label>'+
        '<label class="field"><span>Maximum concurrent hosts</span><input type="number" name="parallel" min="1" max="100" value="10" required></label></div>'+
        '<p class="muted">For immediate starts, the agent picks up the job on its next contact within 60 minutes. Linux and WinGet install the version offered when the job runs.</p>':'')+
      (!demo && canSchedule?'<details><summary>Defer package for a host group</summary><label>Group <select id="exception-group">'+options([...new Set(hosts.map(h=>h.group).filter(Boolean))].map(g=>[g,g]))+'</select></label> <label>Days <input id="exception-days" type="number" min="1" max="365" value="7"></label> <label>Reason <input id="exception-reason" maxlength="500"></label> '+button('Save exception','defer')+'</details>':'')+
      (demo?'<p class="muted">Demo selection is for preview only. Open the live workspace to queue updates.</p>':'')+
      '<p class="form-error" id="patch-error" role="alert"></p></div><footer>'+button('Close','close')+
      (canSchedule&&!demo?'<button class="button primary" type="submit" id="patch-submit">Queue patching</button>':'')+'</footer></form>';
    summarizeSelection();
    dialog.showModal();
  } catch(error) {
    if (attempt===targetRead) message.textContent=error.message;
  } finally { opener.disabled=false; }
}

const selected = () => [...dialog.querySelectorAll('[name="patch-host"]:checked:not(:disabled)')];
function summarizeSelection() {
  const counter=$d('#patch-selected');
  if (!counter) return;
  const length=selected().length;
  counter.textContent=count(length)+' selected hosts';
  const submit=$d('#patch-submit');
  if (submit) submit.disabled=length===0 || Boolean(request?.pending);
}

document.addEventListener('input',event=>{
  if (event.target.id!=='patch-list-query') return;
  filter.q=event.target.value; page=0;
  $('#patch-list-rows').inert=true;
  clearTimeout(searchTimer);
  ++readCount;
  searchTimer=setTimeout(loadPatches,180);
});
document.addEventListener('change',event=>{
  const input=event.target;
  const key=input.dataset.patchFilter;
  if (key) { filter[key]=input.type==='checkbox'?(input.checked?'1':''):input.value;page=0;syncDistributionFilter();clearTimeout(searchTimer);loadPatches(); }
  if (dialog.contains(input) && input.name==='patch-host') summarizeSelection();
  if (dialog.contains(input) && input.name==='when') {
    const scheduled=input.value==='scheduled';
    $d('#patch-wall').hidden=!scheduled;
    $d('[name="wall"]').disabled=!scheduled;
    $d('[name="wall"]').required=scheduled;
    $d('#patch-submit').textContent=scheduled?'Schedule patching':'Queue patching';
  }
});
document.addEventListener('click',event=>{
  const element=event.target.closest('button[data-patch-action]');
  if (!element || element.disabled) return;
  const action=element.dataset.patchAction;
  if (action==='defer' && request && !request.pending) {
    const days=Number($d('#exception-days').value);
    if (!Number.isInteger(days) || days<1 || days>365) { $d('#patch-error').textContent='Enter 1 to 365 days.'; return; }
    element.disabled=true;
    exceptionRequest({channel:request.patch.channel,package:request.patch.package,group:$d('#exception-group').value,reason:$d('#exception-reason').value,expires:Date.now()+days*86400000})
      .then(()=>{dialog.close();loadExceptions();loadPatches();}).catch(error=>{$d('#patch-error').textContent=error.message;}).finally(()=>{element.disabled=false;});
  }
  if (action==='page') { page=Number(element.value);loadPatches(); }
  if (action==='targets' && active?.[Number(element.value)]) openTargets(active[Number(element.value)],element);
  if (action==='close' && !request?.pending) dialog.close();
  if (['select-all','clear-selection'].includes(action) && !request?.pending) {
    for (const field of dialog.querySelectorAll('[name="patch-host"]:not(:disabled)')) field.checked=action==='select-all';
    summarizeSelection();
  }
});
dialog.addEventListener('cancel',event=>{ if (request?.pending) event.preventDefault(); });
dialog.addEventListener('close',()=>{ request?.opener?.focus();request=null; });
dialog.addEventListener('submit',async event=>{
  event.preventDefault();
  const task=request;
  if (demo || !task || task.pending) return;
  const form=new FormData(event.target);
  const targetHosts=selected().map(field=>task.hosts.get(field.value)).filter(Boolean);
  if (!targetHosts.length) return;
  const body={
    channel:task.patch.channel,distribution:task.distribution,package:task.patch.package,requestId:task.requestId,
    when:form.get('when'),wall:form.get('wall')||'',parallel:Number(form.get('parallel')),
    selected:targetHosts.map(host=>({host:host.host,version:host.version}))
  };
  task.pending=true; summarizeSelection();
  const error=$d('#patch-error');
  error.textContent='';
  try {
    await api('',null,body);
    dialog.close();
    const message = $('#patch-list-status');
    message.textContent=(body.when==='now'?'Patch job queued':'Patch job scheduled')+' for '+count(targetHosts.length)+' hosts. ';
    const link=document.createElement('a');
    link.href='/schedules';link.className='text-btn';link.textContent='View schedules and run history';
    message.appendChild(link);
  } catch(failure) {
    error.textContent=failure.message;
  } finally {
    task.pending=false;
    if (dialog.open) summarizeSelection();
  }
});
