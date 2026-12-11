import { timeZone } from './timezone.mjs';
import { PDFDocument, StandardFonts, rgb } from 'pdf-lib';

const labels = { pending:'Updates reported', clear:'No updates reported', unknown:'Inventory needs attention' };
const limit = 500;
const ink = rgb(.08,.15,.22);
const teal = rgb(.01,.34,.30);
const slate = rgb(.27,.34,.41);
const pale = rgb(.93,.96,.96);

const dateFormat = new Intl.DateTimeFormat('en-GB',{ dateStyle:'medium',timeStyle:'short',timeZone });
const stamp = value => value ? dateFormat.format(value) : 'Unavailable';
const scopeLabel = { os:'OS',site:'Site',env:'Environment',group:'Host group',distribution:'Distribution' };
const channelLabel = { linux:'Linux packages','windows-update':'Windows Update',winget:'WinGet',reboot:'Restart' };
const outcomeLabel = {failed:'Failed',action:'Action required',unknown:'Verification pending',missed:'Missed start window'};

export async function makeReportPdf(definition, inventory, packages, failures, differences, vulnerability) {
  const winget=definition.kind==='winget';
  const doc = await PDFDocument.create();
  doc.setTitle(definition.name);
  doc.setAuthor('Patchplan');
  const normal = await doc.embedFont(StandardFonts.Helvetica);
  const bold = await doc.embedFont(StandardFonts.HelveticaBold);
  const margin = 44, width = 507;
  let page, y;
  const clean = (value,font) => Array.from(String(value ?? '').replace(/\s+/gu,' ').trim()).map(ch=>{
    try { font.encodeText(ch); return ch; } catch { return '?'; }
  }).join('');
  function wrap(value, font, size, maximum) {
    const lines = [];
    let line = '', cursor = 0;
    const input = clean(value,font);
    while (cursor < input.length) {
      const char = input[cursor++];
      if (font.widthOfTextAtSize(line+char,size) <= maximum) { line += char; continue; }
      const split = line.lastIndexOf(' ');
      if (split > 0) { lines.push(line.slice(0,split)); line = line.slice(split+1)+char; }
      else { lines.push(line); line = char.trimStart(); }
    }
    return [...lines,line].filter(Boolean);
  }
  function newPage() {
    page = doc.addPage([595,842]);
    page.drawText(definition.demo?'PATCHPLAN  /  DEMO REPORT':definition.kind==='package-inventory'?'PATCHPLAN  /  PACKAGE INVENTORY':vulnerability?'PATCHPLAN  /  VULNERABILITY REPORT':winget?'PATCHPLAN  /  WINGET REPORT':'PATCHPLAN  /  PATCH COMPLIANCE REPORT',{x:margin,y:803,font:bold,size:10,color:teal});
    page.drawLine({start:{x:margin,y:790},end:{x:margin+width,y:790},color:teal,thickness:1});
    y = 766;
  }
  function ensure(height) { if (y-height < 51) newPage(); }
  function line(text,{font=normal,size=10,color=ink}={}) {
    for (const part of wrap(text,font,size,width)) {
      ensure(size+5);
      page.drawText(part,{x:margin,y,font,size,color});
      y -= size+5;
    }
  }
  function table(title, cols, rows, total = rows.length) {
    const sizes = cols.map(([,w])=>w);
    const heading = cols.map(([h])=>h);
    function cells(values, header) {
      const font = header?bold:normal;
      const lines = values.map((value,i)=>wrap(value,font,9,sizes[i]-12).slice(0,40));
      const height = Math.max(1,...lines.map(parts=>parts.length))*12+8;
      if (y-height < 51) { newPage(); line(title+' (continued)',{font:bold,size:12}); cells(heading,true); }
      if (header) page.drawRectangle({x:margin,y:y-height+5,height,width,color:pale});
      let x = margin+5;
      lines.forEach((parts,i)=>{
        parts.forEach((part,j)=>page.drawText(part,{x,y:y-8-j*12,font,size:9,color:ink}));
        x += sizes[i];
      });
      y -= height;
      if (!header) page.drawLine({start:{x:margin,y:y+4},end:{x:margin+width,y:y+4},thickness:.35,color:pale});
    }
    ensure(72);
    y -= 10;
    line(title,{font:bold,size:13,color:teal});
    if (!total) { line('No matching records.',{color:slate}); return; }
    cells(heading,true);
    for (const row of rows) cells(row,false);
    if (total > rows.length) line('Showing '+rows.length+' of '+total+' records.',{color:slate});
  }

  newPage();
  line(definition.name,{font:bold,size:23});
  if (definition.demo) line('Sample data only. This report contains fictional hosts and patch results.',{font:bold,color:teal});
  line('Generated '+stamp(inventory.serverTime)+' ('+timeZone+')',{color:slate});
  line(Object.entries(definition.scope).filter(([k,v])=>scopeLabel[k] && v).map(([k,v])=>scopeLabel[k]+': '+v).join('  |  ') || (definition.scope.hosts?.length?'Scope: Selected hosts':'Scope: All hosts'));
  if (definition.scope.hosts?.length) {
    line('Selected hosts in scope: '+inventory.details.length+' of '+definition.scope.hosts.length,{color:slate});
  }
  if (definition.kind==='package-inventory') {
    table('Reported package inventory',[['Host',86],['Package / update',158],['Installed / KB',87],['Candidate / latest',87],['Reported',89]],
      packages.rows.map(row=>[row.hostname,row.name,row.installed,row.latest,stamp(row.received)]),packages.total);
  } else if (vulnerability) {
    const {hosts,scans,findings}=vulnerability;
    const byHost=new Map(scans.map(scan=>[scan.host,scan]));
    const names=new Map(hosts.map(host=>[host.id,host.name]));
    line('Latest recorded Linux OS package scans. Scan times show the age of the evidence.');
    const statuses={completed:'Completed',partial:'Partial',failed:'Failed',unsupported:'Unsupported'};
    table('Scan coverage',[['Host',100],['Last scan',100],['Status',75],['Findings',52],['CVEs',48],['Scan notes',132]],
      hosts.slice(0,limit).map(host=>{
        const scan=byHost.get(host.id);
        const usable=['completed','partial'].includes(scan?.status);
        return [host.name,stamp(scan?.received),statuses[scan?.status] || 'No scan',usable?scan.total:'—',usable?(scan.uniqueCves ?? '—'):'—',scan?.reason];
      }),hosts.length);
    table('Reported findings by severity',[['Severity',57],['Host',78],['Advisory / package',162],['Installed',104],['Fixed in',106]],
      findings.map(row=>{
        const item=JSON.parse(row.value);
        return [item.severity,names.get(row.host),item.id+' / '+item.package+({running:' (running kernel)','other-kernel':' (other installed kernel)',build:' (kernel build package)',other:'',unknown:' (kernel status unknown)'}[item.scope] ?? ''),item.installed,item.fixed || 'Unreported'];
      }),findings[0]?.count ?? 0);
    line('Partial scans can omit findings. The findings table uses the saved excerpt. CVEs are counted once per host.',{color:slate});
  } else {
    const hosts=inventory.details;
    const stats={pending:0,clear:0,unknown:0,offers:0,incomplete:0};
    for (const h of hosts) { stats[h.status]++; stats.offers+=h.offers; if (!h.complete) stats.incomplete++; }
    const int = n=>new Intl.NumberFormat('en-GB').format(n);
    y -= 8;
    line(int(hosts.length)+' hosts  |  '+int(stats.pending)+' with updates  |  '+int(stats.clear)+' with no updates  |  '+int(stats.unknown)+' with unknown status',{font:bold});
    line(int(stats.offers)+' reported update offers across hosts. '+int(stats.incomplete)+' hosts lack at least one current, complete scan.');
    if (winget) line('WinGet status uses scans up to 12 hours old. Hosts without a current, complete WinGet inventory have incomplete coverage.',{color:slate});
    else line('Patch status uses scans up to 12 hours old. A host may have reported updates and still lack complete coverage. Pending updates can include security fixes flagged by the agent.',{color:slate});
    const groupRows = (keyOf) => [...Map.groupBy(hosts,keyOf)].sort(([a],[b])=>a.localeCompare(b,'en',{numeric:true}))
      .map(([key,rows])=>[key,int(rows.length),int(rows.filter(h=>h.status==='pending').length),
        int(rows.filter(h=>h.status==='clear').length),int(rows.filter(h=>!h.complete).length)]);
    const counts = [['Hosts',50],['Pending',58],['Clear',50],['Incomplete',63]];
    const groups = groupRows(h=>[h.site,h.env,h.group].filter(Boolean).join(' / ') || 'Unassigned');
    table('Patch status by site, environment and group',[['Site / environment / group',286],...counts],groups.slice(0,limit),groups.length);
    const systems = groupRows(h=>[h.osName,h.osName.includes(h.version)?'':h.version].filter(Boolean).join(' · '));
    table('Patch status by OS and version',[['Operating system and version',286],...counts],systems.slice(0,limit),systems.length);
    const hostDetails = hosts.filter(h=>h.status!=='clear').sort((a,b)=>a.status.localeCompare(b.status)||b.offers-a.offers||a.name.localeCompare(b.name));
    table('Hosts to review',[['Host',140],['Group',100],['Status',114],['Offers',48],['Last scan',105]],
      hostDetails.slice(0,limit).map(h=>[h.name,h.group,labels[h.status],int(h.offers),stamp(h.received)]),hostDetails.length);
    table('Pending packages and updates',[['Package or update',155],['Channel',100],['Hosts',48],['Latest report',125],['Security',79]],
      packages.rows.map(p=>[p.name,channelLabel[p.channel],int(p.hosts),stamp(p.received),p.security?'Flagged':'—']),packages.total);
    line('Package details use individual updates included in the agent reports. Truncated scans may have additional offers.',{color:slate});
    const byId=new Map(hosts.map(host=>[host.id,host]));
    if (inventory.criticalOverdue.length) table('Open offers older than 14 days with matching critical Trivy findings',
      [['Host group',124],['Host',115],['Package',162],['First seen',106]],inventory.criticalOverdue.map(r=>[
        byId.get(r.host).group,byId.get(r.host).name,r.package,stamp(r.first_seen)]),inventory.criticalOverdue[0].total);
    table('Update age and resolution',[['Host / group',100],['Package / version',138],['First seen',85],['Days',36],['Resolved',83],['Security',65]],
      inventory.aging.map(r=>[byId.get(r.host).name+' / '+byId.get(r.host).group,r.package+' '+r.version,stamp(r.first_seen),int(Math.floor(((r.resolved ?? inventory.serverTime)-r.first_seen)/86400000)),r.resolved?stamp(r.resolved):'Open',r.security?'Flagged':'—']),inventory.aging[0]?.total ?? 0);
    if (inventory.exceptions.length) table('Active package exceptions',[['Package',110],['Channel',75],['Group',70],['Until',85],['Reason',167]],
      inventory.exceptions.map(r=>[r.package,channelLabel[r.channel],r.host_group,stamp(r.expires),r.reason]),inventory.exceptions.length);
    if (!winget) {
      table('APT repository version differences',[['Package',156],['Installed version',150],['Repository version',150],['Hosts',51]],
        differences.rows.map(r=>[r.name,r.installed,r.latest,int(r.hosts)]),differences.total);
      line('Repository differences are shown separately when the package was not offered as an update. APT priorities can keep a newer backports version out of a standard upgrade.',{color:slate});
    }
    table((winget?'WinGet issues':'Patch and restart issues')+' · last '+definition.days+' days',[['Host / job',142],['Result / date',120],['Requested scope / reported issue',245]],
      failures.rows.map(r=>[r.hostname+' / '+r.name,outcomeLabel[r.state]+' / '+stamp(r.finished),
        (r.packages.length?r.packages.join(', '):r.action==='reboot'?'Restart':'All offered updates')+' · '+r.message.slice(0,425)]),failures.total);
    line('Requested packages identify the job scope. The agent result may only identify the specific failing package in its error message.',{color:slate});
  }
  const pages=doc.getPages();
  pages.forEach((sheet,i)=>sheet.drawText((i+1)+' / '+pages.length,{x:513,y:29,font:normal,size:9,color:slate}));
  return Buffer.from(await doc.save());
}
