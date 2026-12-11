import { timeZone } from '/workspace-timezone.js';
import { canRefreshInBackground, startAutoRefresh } from './auto-refresh.js';
import { isDemoMode } from './model.js';
const demo = isDemoMode();
const $ = q => document.querySelector(q);
const e = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const actions = {linux:'Linux · package updates','windows-update':'Windows Update',winget:'WinGet',reboot:'Restart',trivy:'Trivy vulnerability scan'};
const recurrence = {once:'One time',daily:'Daily',weekly:'Weekly'};
const states = {
  scanned:['Scan completed','green'], waiting:['Waiting','neutral'], running:['Started','blue'], installed:['Installed','green'], verified:['Restart verified','green'],
  failed:['Failed','red'], action:['Action required','amber'], unknown:['Verification pending','amber'],
  missed:['Start window missed','amber'], cancelled:['Cancelled','neutral'], noop:['No updates available','neutral']
};
const planStates = {
  paused:['Pilot rollout paused','amber'], pilot:['Awaiting pilot verification','amber'], active:['Active','green'], waiting:['Waiting for an agent','amber'], running:['Running','blue'],
  issues:['Completed with issues','amber'], finished:['Completed','neutral'], cancelled:['Cancelled','neutral']
};
const channel = h => h.os === 'Linux' ? ['linux'] : ['windows-update','winget'];
const dialog = $('#schedule-dialog');
let hostsById, registeredChannels, info, submit, focused, currentRun = '', resultPage = 0, messageTimer;
let resultGroup='all', resultSearch='', resultRequest=0;
const resultFilters=[['all','All results'],['issues','Issues'],['waiting','Waiting'],['running','Running'],['successful','Successful'],['cancelled','Cancelled']];
const time = value => value ? new Intl.DateTimeFormat('en-GB',{
  dateStyle:'short',timeStyle:'short',timeZone
}).format(value) : '—';
const hostsLabel = count => count === 1 ? '1 host' : count + ' hosts';
const unique = items => [...new Set(items)].filter(Boolean).sort((a,b)=>a.localeCompare(b,'en'));
const options = (rows, selected) => rows.map(([v,label])=>'<option value="'+e(v)+'"'+(v===selected?' selected':'')+'>'+e(label)+'</option>').join('');
const combo = (name, rows, selected) => '<select name="'+name+'" required>'+options(rows,selected)+'</select>';
const field = (label,control,wide = false) => '<label class="field'+(wide?' full':'')+'"><span>'+label+'</span>'+control+'</label>';
const tag = (label, tone) => '<span class="tag '+tone+'"><i></i>'+e(label)+'</span>';

async function api(path, body) {
  if (demo && body) throw new Error('Sample schedules are read-only.');
  const response = await fetch((demo?'/api/demo/schedules':'/api/schedule')+path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});
  const result = await response.json();
  if (!response.ok) throw new Error(result.message || 'The request failed.');
  return result;
}
function notify(text) {
  $('#message').textContent = text;
  clearTimeout(messageTimer);
  if (text) messageTimer = setTimeout(()=>{$('#message').textContent='';},9000);
}
function panel(title, note, content, space = true) {
  return '<section class="panel'+(space?' space-top':'')+'"><div class="panel-head"><div><h2>'+title+'</h2><p>'+note+'</p></div></div>'+content+'</section>';
}
function table(headers, rows) {
  return '<div class="table-wrap"><table><thead><tr>'+headers.map(h=>'<th scope="col">'+h+'</th>').join('')+
    '</tr></thead><tbody>'+rows+'</tbody></table></div>';
}
const empty = text => '<div class="empty">'+e(text)+'</div>';
function button(label, type, value, kind = 'subtle') {
  return '<button type="button" class="button '+kind+'" data-'+type+'="'+e(value)+'">'+e(label)+'</button>';
}

const scheduleFilters = document.createElement('div');
scheduleFilters.className='filter-bar schedule-filters';
scheduleFilters.innerHTML='<input name="q" type="search" aria-label="Search schedules" placeholder="Search schedules…">'+
  [['status','All statuses',Object.entries(planStates).map(([key,[label]])=>[key,label])],
   ['repeat','All recurrences',Object.entries(recurrence)],['action','All actions',Object.entries(actions)]]
    .map(([name,label,rows])=>'<select name="'+name+'" aria-label="'+label+'">'+options([['',label],...rows],'')+'</select>').join('')+
  '<button class="button" type="button">Clear filters</button><span role="status"></span>';
$('#schedule-content').before(scheduleFilters);

function selectedPlans() {
  const values=Object.fromEntries([...scheduleFilters.querySelectorAll('input,select')].map(control=>[control.name,control.value.trim()]));
  const search=values.q.toLowerCase();
  const plans=info.plans.filter(plan=>
    (!values.status || plan.status===values.status) &&
    (!values.repeat || plan.repeat===values.repeat) &&
    (!values.action || plan.action===values.action) &&
    (!search || [plan.name,...plan.packages,...(plan.targetNames??[])].some(value=>String(value??'').toLowerCase().includes(search))));
  const ids=new Set(plans.map(plan=>plan.id));
  const filtered=Object.values(values).some(Boolean);
  return {plans,runs:filtered?info.runs.filter(run=>ids.has(run.plan_id)):info.runs,filtered};
}

function applyScheduleFilters() {
  if (!info) return;
  const {runs}=selectedPlans();
  const detail=$('#run-results');
  if (currentRun && !runs.some(run=>run.id===currentRun)) {
    currentRun='';
    resultRequest++;
  }
  render();
  if (currentRun && detail) $('#run-results').replaceWith(detail);
}
scheduleFilters.addEventListener('input',applyScheduleFilters);
scheduleFilters.querySelector('button').onclick=()=>{
  for (const control of scheduleFilters.querySelectorAll('input,select')) control.value='';
  applyScheduleFilters();
};

let scheduleRefresh = 0;
async function refresh(background = false) {
  const sequence = ++scheduleRefresh;
  const data = await api('');
  if (sequence!==scheduleRefresh || background && !canRefreshInBackground()) return;
  info = data;
  $('#create').hidden=!info.canSchedule;
  $('#clear-completed').hidden=!info.canSchedule;
  hostsById = new Map(info.inventory.map(host=>[host.id,host]));
  registeredChannels = new Map();
  for (const runner of info.runners) {
    if (!registeredChannels.has(runner.host)) registeredChannels.set(runner.host,new Map());
    registeredChannels.get(runner.host).set(runner.channel,runner);
  }
  if (currentRun && !selectedPlans().runs.some(run=>run.id===currentRun)) { currentRun=''; resultRequest++; }
  const previousResults = background && currentRun && $('#run-results');
  render();
  if (previousResults) $('#run-results').replaceWith(previousResults);
  if (currentRun) await results(currentRun,resultPage,background);
}
function render() {
  const out = $('#schedule-content');
  const selection=selectedPlans();
  scheduleFilters.querySelector('[role="status"]').textContent=selection.plans.length+' of '+info.plans.length+' schedules';
  const plans = selection.plans.map(p=>{
    const status = tag(...planStates[p.status]);
    const cancellable = !p.cancelled && (p.next_due || p.waiting);
    const controls = !info.canSchedule?'':button('Edit','edit',p.id)+(cancellable?button('Cancel','cancel',p.id):'')+button('Delete','delete',p.id);
    return '<tr><td><b>'+e(p.name)+'</b><small>'+e(actions[p.action])+'</small></td><td>'+(p.action==='trivy'?'OS packages':p.action==='reboot'?'Restart':e(p.packages.join(', ') || 'All updates'))+
      '</td><td>'+button(hostsLabel(p.targetCount),'targets',p.id)+'</td><td>'+e(recurrence[p.repeat])+'</td><td>'+time(p.next_due)+'</td><td>'+p.window_minutes+' min · '+p.parallel+' concurrent · '+(p.host_delay_minutes||0)+' min between hosts</td><td>'+status+
      '</td><td><div class="actions">'+controls+'</div></td></tr>';
  }).join('');
  const runs = selection.runs.map(r=>{
    const state = r.gateState==='paused'?'paused':r.gateState==='pending'?'pilot':r.running?'running':r.waiting?'waiting':r.cancelled===r.total?'cancelled':r.issues?'issues':'finished';
    return '<tr><td><b>'+e(r.name)+'</b><small>'+e(actions[r.action])+(r.pilotCount?' · Pilot verification required':'')+(r.hostDelayMinutes?' · '+r.hostDelayMinutes+' min between host starts':'')+'</small></td><td>'+time(r.due)+'</td><td>'+time(r.deadline)+
    '</td><td>'+r.done+' / '+r.total+'</td><td>'+r.waiting+'</td><td>'+r.running+'</td><td>'+r.issues+
    '</td><td>'+tag(...planStates[state])+'</td><td>'+button('View host results','run',r.id)+'</td></tr>';
  }).join('');
  out.innerHTML = panel('Schedules','Start times use '+timeZone+'. Fixed lists are saved at creation. Dynamic groups resolve at each run.',
    plans?table(['Job','Package / KB','Hosts','Recurrence','Next start','Start window / limit','Status',''],plans):empty(selection.filtered?'No schedules match the filters.':'Create a schedule for patching or restarting hosts.'),false)+
    panel('Run history','The latest 80 runs with results and installed packages for each host.',
    runs?table(['Job','Start time','Latest start','Successful','Waiting','Running','Issues','Status',''],runs):empty(selection.filtered?'No runs for the selected schedules.':'No runs yet.'))+
    '<div id="run-results"></div>';
}

async function results(run, requestedPage, background = false) {
  if (currentRun!==run) { resultGroup='all'; resultSearch=''; }
  currentRun=run;
  const sequence=++resultRequest;
  const params=new URLSearchParams({id:run,page:requestedPage,state:resultGroup,q:resultSearch});
  const {rows,total,name,page} = await api('/result?'+params);
  if (sequence!==resultRequest || background && !canRefreshInBackground()) return;
  resultPage=page;
  const filters='<form id="result-filter" class="filter-bar schedule-filters"><input type="search" name="query" maxlength="200" aria-label="Search host results" placeholder="Search hostname" value="'+e(resultSearch)+'">'+
    '<select name="state" aria-label="Result status">'+options(resultFilters,resultGroup)+'</select><button class="button" type="submit">Apply filters</button></form>';
  const lines = rows.map(r=>{
    const [label,tone] = states[r.state] || [r.state,'neutral'];
    const verification = r.state==='unknown' ? '<p class="inventory-notes">'+e(r.verification==='fresh'?
      'Fresh complete inventory received · '+time(r.inventory_received)+' · '+r.inventory_total+' updates reported. Review this evidence before releasing the host.':
      r.verification==='failed'?'The latest inventory scan failed · '+time(r.inventory_scan_error_at)+' · '+(r.inventory_scan_error || 'No scan details reported')+'. Queue another inventory scan.':
      r.verification==='scanning'?'Scan requested · awaiting report · '+time(r.inventory_scan_started_at)+' · waiting for its report. Queue another scan if this request times out.':
      r.verification==='incomplete'?'The latest status scan is incomplete. Do not release or retry from partial evidence.':
      r.verification==='requested'?'Inventory scan queued · waiting for the agent to report inventory.':
      'No fresh status scan is available after this interruption.')+'</p>' : '';
    const detail = (r.report ? '<details><summary>View job result</summary><pre>'+e(r.report.message)+
      (r.report.operatorNote?' '+e(r.report.operatorNote):'')+'</pre>'+
      (r.report.installed?'<b>Package changes</b><pre>'+e(r.report.installed)+'</pre>':'')+
      (['linux','windows-update','winget'].includes(r.channel) && r.action!=='reboot' && r.action!=='trivy'?
        '<b>Package manager output</b>'+(r.report.packageOutput?'<pre>'+e(r.report.packageOutput)+'</pre>':
          '<p>No package manager output was reported for this run.</p>'):'')+'</details>' : '—')+verification;
    return '<tr><td><b>'+e(r.hostname)+'</b></td><td>'+tag(label,tone)+(r.report?.reboot?' '+tag('Restart required','amber'):'')+
      '</td><td>'+time(r.started)+'</td><td>'+time(r.finished)+'</td><td class="schedule-results">'+detail+
      (r.blocking_id?'<div class="schedule-action"><small>Blocked by '+e(r.blocking_name)+' · '+e(states[r.blocking_state][0])+'</small>'+
      button('View blocking run','run',r.blocking_id)+'</div>':'')+
      (info.canSchedule && r.state==='unknown' && r.canRescan && r.verification!=='fresh'?'<div class="schedule-action">'+
      '<button class="text-btn" type="button" data-rescan-host="'+e(r.host)+'" data-rescan-channel="'+e(r.channel)+'">'+
      (['requested','scanning'].includes(r.verification)?'Queue inventory scan again':'Queue inventory scan')+'</button></div>':'')+
      (info.canSchedule && (r.state==='running' || r.state==='unknown' && r.verification==='fresh')?'<div class="schedule-action">'+
      '<button class="text-btn" type="button" data-run-id="'+e(r.run_id)+'" data-release="'+e(r.host)+'" data-expected-state="'+r.state+'">Release after verification</button></div>':'')+'</td></tr>';
  }).join('');
  $('#run-results').innerHTML = panel('Host results',e(name || 'Run'),filters+(lines
    ? table(['Host','Status','Started','Finished','Result and log'],lines)+
      '<div class="table-foot"><span>'+ (page*50+1)+'–'+Math.min(total,(page+1)*50)+' of '+total+'</span><div class="actions">'+
      (page>0?button('Previous','page',page-1):'')+((page+1)*50<total?button('Next','page',page+1):'')+'</div></div>'
    : empty('No host results match the filters.')));
}

function open(title, intro, html, label, handler) {
  submit=handler;
  focused=document.activeElement;
  dialog.innerHTML = '<form><header class="dialog-head"><div><h2 id="schedule-dialog-title">'+e(title)+'</h2><p>'+e(intro)+'</p></div></header>'+
    '<div class="dialog-body">'+html+'<p class="form-error" id="form-error" role="alert"></p></div>'+
    '<footer><button type="button" class="button" data-close>Close</button>'+(label?'<button type="submit" class="button primary">'+e(label)+'</button>':'')+'</footer></form>';
  if (!dialog.open) dialog.showModal();
}
const matches = (h, action) => !h.removing && (action==='reboot'||channel(h).includes(action==='trivy'?'linux':action));
const val = (form, key) => String(form.get(key)??'').trim();
function planForm(plan, rebootHost = null, presetAction = 'reboot') {
  if (!info?.inventory.length) return notify('Add hosts to your inventory first.');
  const available = info.inventory;
  const optionalStart = Boolean(plan && plan.next_due === null);
  const title = plan ? 'Edit schedule' : 'New schedule';
  const description = plan ? 'Changes apply to future runs. Existing host jobs and results are preserved.' :
    'Choose the action, target hosts and start time.';
  open(title,description,
    '<div class="form-grid">'+
    field('Job name','<input name="name" maxlength="160" value="'+e(plan?.name ?? (rebootHost ? actions[presetAction]+' · '+rebootHost.name : ''))+'" required>')+
    field('Action',combo('action',Object.entries(actions),plan?.action ?? (rebootHost ? presetAction : undefined)))+
    (optionalStart?'<label class="field full"><span><input type="checkbox" name="reschedule"> Set a new start time</span></label>':'')+
    field('Start time ('+timeZone+')','<input type="datetime-local" name="wall" value="'+e(plan?.nextWall)+'" '+(optionalStart?'disabled':'required')+'>')+
    field('Recurrence',combo('repeat',Object.entries(recurrence),plan?.repeat))+
    field('Start window (minutes)','<input type="number" name="window" min="5" max="720" value="'+(plan?.window_minutes??60)+'" required>')+
    field('Maximum concurrent hosts','<input type="number" name="parallel" min="1" max="100" value="'+(plan?.parallel??1)+'" required>')+
    field('Delay between host starts (minutes)','<input type="number" name="hostDelay" min="0" max="1440" value="'+(plan?.host_delay_minutes??0)+'" required>')+
    '<div id="schedule-distribution">'+field('Distribution',combo('distribution',[
      ['','All distributions'],...unique(available.map(h=>h.distribution).filter(Boolean)).map(value=>[value,value])
    ]))+'</div>'+
    field('Targets',combo('scope',[['selected','Selected hosts'],['group','Host group']]),true)+'</div>'+
    '<div id="group-picker" class="schedule-selects" hidden>'+
    field('Group membership',combo('membership',[['fixed','Fixed host list'],['dynamic','Current members at run time']],plan?.membership?'dynamic':'fixed'))+
    field('Host group',combo('group',[['','Select group'],...unique(available.map(h=>h.group)).map(v=>[v,v])]))+
    field('Site',combo('site',[['','All sites'],...unique(available.map(h=>h.site)).map(v=>[v,v])]))+
    field('Environment',combo('env',[['','All environments'],...unique(available.map(h=>h.env)).map(v=>[v,v])]))+
    '</div><div id="host-picker"><div class="picker-search schedule-host-search"><input type="search" id="schedule-search" placeholder="Search by host, group, site or environment" aria-label="Search hosts">'+
    button('Select visible','pick','yes','')+button('Clear visible','pick','no','')+'</div><div id="target-hosts" class="picker-items"></div></div>'+
    '<label class="field" id="pilot-picker">Pilot hosts (optional)<select multiple name="pilots" aria-label="Pilot hosts"></select></label><p class="muted" id="target-count"></p><div id="package-fields" class="form-grid schedule-filters">'+
    field('Package IDs or KB numbers','<textarea rows="2" name="packages" maxlength="4000">'+e(plan?.packages.join('\n'))+'</textarea>',true)+
    '<label class="field full"><span><input type="checkbox" name="all" '+(plan&&!plan.packages.length?'checked':'')+'> Install all available updates when the list is empty</span></label></div>'+
    '<label id="reboot-confirm" class="field schedule-warning" hidden><span><input type="checkbox" name="confirmReboot"> Allow the selected hosts to restart</span></label>',
    'Save schedule',async form=>{
      await api(plan?'/edit':'/plans',{id:plan?.id,revision:plan?.revision,reschedule:form.has('reschedule'),name:val(form,'name'),action:val(form,'action'),wall:val(form,'wall'),repeat:val(form,'repeat'),window:Number(val(form,'window')),
        pilots:form.getAll('pilots'),dynamic:val(form,'scope')==='group' && val(form,'membership')==='dynamic',parallel:Number(val(form,'parallel')),hostDelay:Number(val(form,'hostDelay')),scope:val(form,'scope'),distribution:val(form,'distribution'),group:val(form,'group'),site:val(form,'site'),env:val(form,'env'),
        packages:['reboot','trivy'].includes(val(form,'action'))?'':val(form,'packages'),all:form.has('all'),confirmReboot:form.has('confirmReboot'),targets:form.getAll('target')});
      dialog.close();
      await refresh();
      notify('Schedule saved.');
    });
  $('#group-picker').querySelectorAll('select').forEach(select=>{select.required=false;});
  dialog.querySelector('[name=pilots]').dataset.initial=JSON.stringify(plan?.pilots ?? []);
  if (plan?.membership) {
    const fields=dialog.querySelector('form').elements;
    fields.scope.value='group';
    for (const key of ['group','site','env','distribution']) fields[key].value=plan.membership[key] || '';
  }
  buildPicker(rebootHost ? [rebootHost.id] : plan?.targets.map(target=>target.id));
}
function updateStartFields(form) {
  const hasStart = !form.elements.reschedule || form.elements.reschedule.checked;
  form.elements.wall.disabled = !hasStart;
  form.elements.wall.required = hasStart;
  $('#reboot-confirm').hidden = form.elements.action.value !== 'reboot' || !hasStart;
}
function buildPicker(initialTargets) {
  const form=dialog.querySelector('form');
  if (!form?.elements.action) return;
  const action=form.elements.action.value, groupMode=form.elements.scope.value==='group';
  const search=$('#schedule-search').value.toLowerCase().trim();
  const prior=new Set(initialTargets ?? [...form.querySelectorAll('[name="target"]:checked')].map(t=>t.value));
  const distribution = form.elements.distribution;
  distribution.required = false;
  const previous = distribution.value;
  const choices = unique(info.inventory.filter(host=>matches(host,action)).map(host=>host.distribution).filter(Boolean));
  distribution.innerHTML=options([['','All distributions'],...choices.map(value=>[value,value])],previous);
  distribution.value=choices.includes(previous)?previous:'';
  const eligible=info.inventory.filter(h=>matches(h,action) && (!distribution.value || h.distribution===distribution.value));
  $('#group-picker').hidden=!groupMode;
  $('#host-picker').hidden=groupMode;
  $('#package-fields').hidden=['reboot','trivy'].includes(action);
  updateStartFields(form);
  form.elements.packages.placeholder={linux:'openssl curl',winget:'Microsoft.PowerToys', 'windows-update':'KB5060000'}[action]||'';
  $('#target-hosts').innerHTML=eligible.map(h=>{
    const visible=[h.name,h.group,h.site,h.env,h.os].join(' ').toLowerCase().includes(search);
    return '<label class="picker-row" '+(visible?'':'hidden')+'><input type="checkbox" name="target" value="'+e(h.id)+'" '+(prior.has(h.id)?'checked':'')+
      '><span><b>'+e(h.name)+'</b><small>'+e([h.os,h.site,h.env,h.group].join(' · '))+'</small></span></label>';
  }).join('');
  updateCount();
}
function updateCount() {
  const form=dialog.querySelector('form');
  if (!form?.elements.action) return;
  const action=form.elements.action.value;
  const found=form.elements.scope.value==='group'
    ? info.inventory.filter(h=>matches(h,action)&&(!form.elements.distribution.value||h.distribution===form.elements.distribution.value)&&h.group===form.elements.group.value&&(!form.elements.site.value||h.site===form.elements.site.value)&&(!form.elements.env.value||h.env===form.elements.env.value))
    : [...form.querySelectorAll('[name="target"]:checked')].map(t=>hostsById.get(t.value));
  const pilots=form.elements.pilots, previous=pilots.dataset.ready ? [...pilots.selectedOptions].map(o=>o.value) : JSON.parse(pilots.dataset.initial || '[]');
  pilots.dataset.ready='true';
  const allowPilot=!['trivy','reboot'].includes(action) && found.length>1 && !(form.elements.scope.value==='group' && form.elements.membership.value==='dynamic');
  $('#pilot-picker').hidden=!allowPilot;
  pilots.replaceChildren(...(allowPilot?found:[]).map(h=>new Option(h.name,h.id,false,previous.includes(h.id))));
  let missing=0, neverSeen=0, stale=0;
  for (const host of found) {
    const runner=registeredChannels.get(host.id)?.get(action==='reboot'?channel(host)[0]:action==='trivy'?'linux':action);
    if (!runner) missing++;
    else if (!runner.last_seen) neverSeen++;
    else if (info.serverTime-runner.last_seen>info.contactThresholdHours*3600000) stale++;
  }
  const hints=[hostsLabel(found.length)+' selected'];
  if (missing) hints.push(missing+' without a registered agent');
  if (neverSeen) hints.push(neverSeen+' awaiting first contact');
  if (stale) hints.push(stale+' last seen over '+info.contactThresholdHours+' h ago');
  $('#target-count').textContent=hints.join(' · ');
}

function confirmAction(title, desc, label, handler) {
  open(title,desc,'',label,async()=>{
    await handler();
    dialog.close();
    await refresh();
    notify('Change saved.');
  });
}

$('#schedule-content').addEventListener('submit',event=>{
  if (event.target.id!=='result-filter') return;
  event.preventDefault();
  const values=new FormData(event.target);
  resultSearch=val(values,'query');
  resultGroup=val(values,'state');
  results(currentRun,0).catch(error=>notify(error.message));
});
$('#refresh').addEventListener('click',()=>refresh().catch(error=>notify(error.message)));
$('#clear-completed').addEventListener('click',()=>{
  open('Clear completed one-time schedules?', 'Completed one-time schedules will be removed from the list. Run history is kept.',
    '', 'Clear schedules', async()=>{
      const {removed}=await api('/clear-completed',{});
      dialog.close();
      await refresh();
      notify(removed ? 'Schedules cleared: '+removed : 'No completed one-time schedules to clear.');
    });
});
$('#create').addEventListener('click',()=>planForm());
dialog.addEventListener('input',event=>{if(event.target.id==='schedule-search') buildPicker();});
dialog.addEventListener('change',event=>{
  const target=event.target;
  if (['action','scope','distribution'].includes(target.name)) buildPicker();
  if (target.name==='reschedule') updateStartFields(target.form);
  if (['target','group','site','env','membership'].includes(target.name)) updateCount();
});
dialog.addEventListener('close',()=>{if(focused?.isConnected) focused.focus();});
dialog.addEventListener('submit',async event=>{
  event.preventDefault();
  const control=event.submitter;
  if (!control||control.disabled||!submit) return;
  control.disabled=true;
  const error=$('#form-error');
  error.textContent='';
  try { await submit(new FormData(event.target)); } catch (failure) { if(error.isConnected)error.textContent=failure.message;else notify(failure.message); }
  finally { control.disabled=false; }
});
document.addEventListener('click',async event=>{
  const control=event.target.closest('button');
  if (!control) return;
  try {
    if ('close' in control.dataset) dialog.close();
    if ('pick' in control.dataset) {
      dialog.querySelectorAll('.picker-row:not([hidden]) input').forEach(t=>{t.checked=control.dataset.pick==='yes';});
      updateCount();
    }
    if ('edit' in control.dataset) {
      const plan = await api('/plan?id='+encodeURIComponent(control.dataset.edit));
      planForm(plan);
    }
    if ('cancel' in control.dataset) {
      const plan = info.plans.find(p=>p.id===control.dataset.cancel);
      confirmAction('Cancel schedule','Future runs and waiting jobs will be cancelled. Jobs already running will continue.',
        'Cancel schedule',()=>api('/cancel',{id:plan.id,revision:plan.revision}));
    }
    if ('delete' in control.dataset) {
      const plan = info.plans.find(p=>p.id===control.dataset.delete);
      confirmAction('Delete '+plan.name+'?','Waiting jobs will be cancelled. Running jobs will continue and run history will be kept.',
        'Delete schedule',()=>api('/delete',{id:plan.id,revision:plan.revision}));
    }
    if ('targets' in control.dataset) {
      const {name,targets} = await api('/targets?id='+encodeURIComponent(control.dataset.targets));
      open('Target hosts · '+name,hostsLabel(targets.length)+' in the saved selection.',
        table(['Hostname','Agent channel'],targets.map(h=>'<tr><td>'+e(h.name)+'</td><td>'+e(actions[h.channel])+'</td></tr>').join('')),'');
    }
    if ('run' in control.dataset) {await results(control.dataset.run,0);$('#run-results').scrollIntoView({block:'start'});}
    if ('page' in control.dataset) await results(currentRun,Number(control.dataset.page));
    if ('rescanHost' in control.dataset) {
      await api('/inventory/rescan',{host:control.dataset.rescanHost,channel:control.dataset.rescanChannel});
      notify('Inventory scan request refreshed. The agent will run it on its next contact.');
      await results(currentRun,resultPage);
    }
    if ('release' in control.dataset) {
      const run=control.dataset.runId, host=control.dataset.release, state=control.dataset.expectedState;
      open('Release host',state==='unknown'?'A fresh complete inventory is available. Review it and confirm that the host is idle and has no pending restart.':'Confirm that the agent is idle, no patch process is still running and no maintenance restart is pending.',
        '<label class="check-inline"><input type="checkbox" name="verifiedIdle" required> I verified that this host is safe to release</label>',
        'Release host',async form=>{
          await api('/release',{id:run,host,state,confirmed:form.has('verifiedIdle')});
          dialog.close();
          await refresh();
          notify('Host released.');
        });
    }
  } catch(error) { notify(error.message); }
});
if (demo) {
  $('#create').hidden=true;
  $('.context').innerHTML='<i></i>Sample data';
  $('.page-head p').textContent='Explore sample schedules and run results.';
}
refresh().then(async()=>{
  const params=new URLSearchParams(location.search), action=params.has('trivy')?'trivy':'reboot';
  if (params.get('edit') && !demo && info?.canSchedule) {
    planForm(await api('/plan?id='+encodeURIComponent(params.get('edit')))); return;
  }
  const hostId=params.get(action);
  if (!hostId || demo) return;
  if (!info?.canSchedule) return notify('You do not have permission to schedule a restart.');
  const host = hostsById.get(hostId);
  if (!host || !matches(host,action)) return notify('This host is unavailable for scheduling.');
  planForm(undefined,host,action);
}).catch(error=>notify(error.message));

if (!demo) startAutoRefresh(()=>refresh(true));
