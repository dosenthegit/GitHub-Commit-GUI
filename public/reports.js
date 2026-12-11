import { timeZone } from '/workspace-timezone.js';
import { isDemoMode } from './model.js';

const demo = isDemoMode();
const reportApi = demo ? '/api/demo/reports' : '/api/reports';
const $ = selector => document.querySelector(selector);
const e = value => String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[char]);
const date = new Intl.DateTimeFormat('en-GB',{dateStyle:'medium',timeStyle:'short',timeZone});
const time = value=>value?date.format(value):'—';
const scopes = {os:'Operating system',site:'Site',env:'Environment',group:'Host group',distribution:'Distribution'};
const types = {patch:'Patch compliance',vulnerabilities:'Vulnerabilities (Linux)',winget:'WinGet','package-inventory':'Package inventory'};
const cadence = {manual:'Manual only',once:'One time',daily:'Daily',weekly:'Weekly'};
const states = {sending:['Sending','blue'],sent:['Accepted by SMTP','green'],partial:['Partially accepted','amber'],
  failed:['Failed','red'],unknown:['Unconfirmed','amber']};
const dialog = $('#report-dialog');
const output = $('#report-content');
const message = text=>{$('#report-message').textContent=text;};
let data, submitAction;

async function request(path='',body) {
  const options=body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{};
  const response=await fetch(reportApi+path,options);
  const payload=await response.json();
  if (!response.ok) throw new Error(payload.message || 'The request failed.');
  return payload;
}
const tag = (text,tone)=>'<span class="tag '+tone+'"><i></i>'+e(text)+'</span>';
const section = (title,description,content)=>'<section class="panel space-top"><div class="panel-head"><div><h2>'+e(title)+'</h2><p>'+e(description)+'</p></div></div>'+content+'</section>';
const empty = text => '<div class="empty">'+e(text)+'</div>';
const table = (labels,rows)=>'<div class="table-wrap"><table><thead><tr>'+labels.map(label=>'<th scope="col">'+e(label)+'</th>').join('')+'</tr></thead><tbody>'+rows+'</tbody></table></div>';
const action = (label,type,id)=>'<button type="button" class="button" data-'+type+'="'+e(id)+'">'+label+'</button>';
const scopeLabel = scope => Object.entries(scope).filter(([k,v])=>k==='hosts'?v.length:v).map(([k,v])=>k==='hosts'?v.length+' selected hosts':scopes[k]+': '+v).join(' · ') || 'All hosts';
const status = report=>report.cadence==='manual'?tag('Manual','neutral'):!report.enabled?tag('Paused','neutral'):
  report.next_due?tag('Scheduled','blue'):tag('Finished','neutral');

const demoPdf = (name,scope={},days=30,kind="patch") => {
  const {hosts=[],...filters}=scope;
  const params=new URLSearchParams({name,days,kind,...filters});
  for (const id of hosts) params.append('hosts',id);
  return reportApi+'/pdf?'+params;
};

function renderDemoReports() {
  const presets = [
    ['Linux vulnerability report',{kind:'vulnerabilities'},'Sample Linux scan coverage and findings'],
    ['Package inventory',{kind:'package-inventory'},'Installed packages, Windows applications and updates'],
    ['WinGet application updates',{kind:'winget'},'WinGet update offers and job issues'],
    ['Fleet patch compliance',{},'All sample hosts across Linux and Windows'],
    ['Linux patch compliance',{os:'Linux'},'Linux package updates and repository version differences'],
    ['Windows patch compliance',{os:'Windows'},'Windows Update and WinGet results']
  ];
  const rows=presets.map(([name,scope,description])=>'<tr><td><b>'+e(name)+'</b><small>'+e(description)+'</small></td>'+
    '<td><a class="button" href="'+e(demoPdf(name,scope))+'">Download PDF</a></td></tr>').join('');
  output.innerHTML=section('Sample reports',data.hostCount+' sample hosts. Choose a preset or create a filtered PDF.',table(['Report','Action'],rows));
}

async function refresh() {
  data=await request();
  $('#new-report').hidden=!(demo || data.canManage);
  if (demo) { renderDemoReports(); return; }
  const summary=data.smtp.configured ? 'Reports are sent from '+data.smtp.from+' ('+data.smtp.mode.toUpperCase()+').' :
    (data.smtp.error || 'Configure SMTP in the server environment to enable email delivery.')+' PDF downloads are available.';
  const rows=data.definitions.map(report=>'<tr><td><b>'+e(report.name)+'</b><small>'+e(types[report.kind] ?? types.patch)+' · '+e(scopeLabel(report.scope))+'</small></td>'+
    '<td>'+e(report.recipients.join(', ') || '—')+'</td><td>'+e(cadence[report.cadence])+'</td><td>'+time(report.next_due)+'</td>'+
    '<td>'+status(report)+'</td><td><div class="actions"><a class="button" href="/api/reports/pdf?id='+encodeURIComponent(report.id)+'">Download PDF</a>'+
    (data.canManage&&data.smtp.configured&&report.recipients.length?action('Send now','send',report.id):'')+
    (data.canManage?action('Edit','edit',report.id)+action('Delete','delete',report.id):'')+'</div></td></tr>').join('');
  const history=data.deliveries.map(run=>{
    const [label,tone]=states[run.status]??['Unknown','neutral'];
    return '<tr><td><b>'+e(run.name)+'</b><small>'+e(run.sender)+' → '+e(run.recipients.join(', '))+'</small></td>'+
      '<td>'+time(run.started)+'</td><td>'+e(run.trigger==='manual'?'Manual':'Scheduled')+'</td><td>'+tag(label,tone)+'</td>'+
      '<td>'+e(run.detail||'—')+'</td></tr>';
  }).join('');
  output.innerHTML=section('Saved reports',summary,rows?table(['Name / scope','Recipients','Recurrence','Next send ('+timeZone+')','Status','Actions'],rows):
    empty('Create a report to download a PDF or set up delivery.'))+
    section('Delivery history','Most recent 50 deliveries. Acceptance confirms SMTP submission.',history?
    table(['Report','Started ('+timeZone+')','Trigger','Status','Details'],history):empty('No email deliveries yet.'));
}
const field = (label,html,full=false)=>'<label class="field'+(full?' full':'')+'"><span>'+label+'</span>'+html+'</label>';
const select = (name,options,current)=>'<select name="'+name+'">'+options.map(([label,value])=>
  '<option value="'+e(value)+'"'+(value===current?' selected':'')+'>'+e(label)+'</option>').join('')+'</select>';

function open(title,description,body,button,handler) {
  submitAction=handler;
  dialog.innerHTML='<form><header class="dialog-head"><div><h2 id="report-dialog-title">'+e(title)+'</h2><p>'+e(description)+'</p></div></header>'+
    '<div class="dialog-body">'+body+'<p class="form-error" role="alert"></p></div><footer><button type="button" class="button" data-close>Cancel</button>'+
    '<button type="submit" class="button primary">'+e(button)+'</button></footer></form>';
  dialog.showModal();
  syncReportFields();
}
function distributionChoices(os) {
  const values = data.options.distributions ?? {};
  return os ? values[os] ?? [] : [...new Set(Object.values(values).flat())].sort((a,b)=>a.localeCompare(b,'en'));
}
function reportFields(report) {
  const filters = Object.entries(scopes).map(([key,label])=>{
    const os=report.kind==='winget'?'Windows':report.kind==='vulnerabilities'?'Linux':report.scope.os;
    const choices=key==='distribution' ? distributionChoices(os) : data.options[key] ?? [];
    const values=[...new Set([...choices,report.scope[key]].filter(Boolean))];
    return field(label,select(key,[['All',''],...values.map(v=>[v,v])],report.scope[key]||''));
  }).join('');
  const hostNames=new Map((data.options.hosts??[]).map(host=>[host.id,host.name]));
  const selected=new Set(report.scope.hosts??[]);
  const hostIds=new Set([...hostNames.keys(),...selected]);
  const hostPicker='<fieldset class="field full report-host-picker"><legend>Hosts</legend><p id="report-host-count" role="status"></p>'+
    '<input type="search" name="hostSearch" placeholder="Search hosts…" aria-label="Search hosts">'+
    '<div class="report-host-list">'+[...hostIds].map(id=>
      '<label class="report-host-row" data-report-host><input type="checkbox" name="hosts" value="'+e(id)+'"'+
      (selected.has(id)?' checked':'')+ '><span>'+e(hostNames.get(id)??('Unavailable host ('+id+')'))+'</span></label>').join('')+'</div></fieldset>';
  return field('Report name','<input name="name" required maxlength="120" value="'+e(report.name)+'">',true)+field('Report type',select('kind',Object.entries(types).map(([id,label])=>[label,id]),report.kind || 'patch'))+filters+
    field('Issue history (days)','<input type="number" min="1" max="365" required name="days" value="'+report.days+'">')+hostPicker;
}
function syncReportFields(resetDistribution = false) {
  const fields=dialog.querySelector('form').elements;
  if (!fields.kind) return;
  const vulnerability=fields.kind.value==='vulnerabilities';
  fields.days.closest('label').hidden=vulnerability || fields.kind.value==='package-inventory';
  fields.os.closest('label').hidden=vulnerability || fields.kind.value==='winget';
  if (resetDistribution) {
    const os=vulnerability?'Linux':fields.kind.value==='winget'?'Windows':fields.os.value;
    const choices=distributionChoices(os);
    const previous=fields.distribution.value;
    fields.distribution.replaceChildren(new Option('All',''),...choices.map(value=>new Option(value,value)));
    fields.distribution.value=choices.includes(previous)?previous:'';
  }
  const hostById=new Map((data.options.hosts??[]).map(host=>[host.id,host]));
  const os=vulnerability?'Linux':fields.kind.value==='winget'?'Windows':fields.os.value;
  const search=fields.hostSearch.value.trim().toLowerCase();
  let selected=0;
  for (const label of dialog.querySelectorAll('[data-report-host]')) {
    const checkbox=label.querySelector('input');
    const host=hostById.get(checkbox.value);
    const matches=host && (!os || host.os===os) &&
      ['site','env','group','distribution'].every(key=>!fields[key].value || host[key]===fields[key].value);
    label.hidden=!checkbox.checked && (!matches || !host.name.toLowerCase().includes(search));
    if (checkbox.checked) selected++;
  }
  dialog.querySelector('#report-host-count').textContent=selected?
    selected+' selected · report filters also apply':'All hosts matching the report filters';

}
function selectedScope(form) {
  const scope=Object.fromEntries(Object.keys(scopes).map(key=>[key,key==='os' && form.get('kind')==='vulnerabilities'?'Linux':
    key==='os' && form.get('kind')==='winget'?'Windows':String(form.get(key)??'')]));
  return {...scope,hosts:form.getAll('hosts')};
}
function demoReportForm() {
  open('New demo report','Choose which sample hosts and patch results to include.',
    '<div class="form-grid">'+reportFields({name:'Sample patch compliance report',scope:{},days:30})+'</div>',
    'Download PDF',async form=>{
      const response=await fetch(demoPdf(form.get('name'),selectedScope(form),form.get('days'),form.get('kind')));
      if (!response.ok) throw new Error((await response.json()).message || 'Could not generate the demo report.');
      const url=URL.createObjectURL(await response.blob());
      const link=document.createElement('a');
      link.href=url;
      link.download='patchplan-demo-report.pdf';
      link.click();
      setTimeout(()=>URL.revokeObjectURL(url),30_000);
      return 'Demo PDF generated.';
    });
}
function edit(report) {
  if (!data) return;
  if (demo) { demoReportForm(); return; }
  const r=report??{scope:{},recipients:[],days:30,cadence:'manual',wall:'',enabled:true};
  open(report?'Edit report':'New report','Select the scope, issue history window and email delivery settings.',
    '<div class="form-grid">'+reportFields(r)+
    field('Delivery',select('cadence',Object.entries(cadence).map(([id,label])=>[label,id]),r.cadence))+
    field('Recipients','<textarea name="recipients" rows="3" placeholder="ops@example.com, patching@example.com">'+e(r.recipients.join(', '))+'</textarea>',true)+
    '<div id="report-start">'+field('First send ('+timeZone+')','<input name="wall" type="datetime-local" value="'+e(r.wall)+'">')+
    '<label class="check-inline"><input name="enabled" type="checkbox"'+(r.enabled?' checked':'')+'> Enable scheduled delivery</label></div></div>',
    'Save report',async form=>{
      const pick = key=>String(form.get(key)??'');
      await request('',{id:report?.id,revision:report?.revision,name:pick('name'),kind:pick('kind'),days:Number(pick('days')),cadence:pick('cadence'),
        wall:pick('wall'),enabled:form.has('enabled'),scope:selectedScope(form),
        recipients:pick('recipients').split(/[,;\s]+/).filter(Boolean)});
      return 'Report saved.';
    });
  deliveryFields();
}
function deliveryFields() {
  const form=dialog.querySelector('form');
  const scheduled=form.elements.cadence.value!=='manual';
  $('#report-start').hidden=!scheduled;
  form.elements.wall.required=scheduled;
}
$('#new-report').addEventListener('click',()=>edit());
$('#reload').addEventListener('click',()=>refresh().catch(error=>message(error.message)));
dialog.addEventListener('change',event=>{if(event.target.name!=='cadence') syncReportFields(['kind','os'].includes(event.target.name)); if(event.target.name==='cadence') deliveryFields();});
dialog.addEventListener('click',event=>{if(event.target.closest('[data-close]')&&!dialog.querySelector('[type=submit]').disabled)dialog.close();});
dialog.addEventListener('cancel',event=>{if(dialog.querySelector('[type=submit]').disabled)event.preventDefault();});
dialog.addEventListener('submit',async event=>{
  event.preventDefault();
  const button=event.submitter;
  if (!button||button.disabled) return;
  button.disabled=true;
  const formError=dialog.querySelector('.form-error');
  formError.textContent='';
  try {
    const result=await submitAction(new FormData(event.target));
    dialog.close();
    message(result);
    await refresh().catch(error=>message(error.message));
  } catch (error) { formError.textContent=error.message; }
  finally {button.disabled=false;}
});
output.addEventListener('click',event=>{
  const button=event.target.closest('button');
  if (!button || demo) return;
  const {edit:id,send,delete:remove}=button.dataset;
  const report=data.definitions.find(item=>item.id===(id??send??remove));
  if (!report) return;
  if (id) edit(report);
  if (send) open('Send '+report.name+' now?','The PDF will be emailed to '+report.recipients.join(', ')+'.','',
    'Send report',async()=>{const result=await request('/send',{id:report.id,revision:report.revision});return result.detail;});
  if (remove) open('Delete '+report.name+'?','Future deliveries will be removed. Existing delivery history is retained.','',
    'Delete report',async()=>{await request('/delete',{id:report.id,revision:report.revision});return 'Report deleted.';});
});
if (demo) {
  $('#demo-reports-banner').hidden=false;
  $('#reports-intro').textContent='Download patch compliance, WinGet and vulnerability PDFs for the demo inventory.';
  $('#open-live-reports').addEventListener('click',()=>{
    localStorage.setItem('patchplan-mode','live');
    location.reload();
  });
}
refresh().catch(error=>message(error.message));

dialog.addEventListener('input',event=>{if(event.target.name==='hostSearch') syncReportFields();});
