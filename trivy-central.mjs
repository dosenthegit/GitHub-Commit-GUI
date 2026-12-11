import { randomUUID, X509Certificate } from 'node:crypto';
import { spawn } from 'node:child_process';
import { mkdir, mkdtemp, open, readFile, rm, stat, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { gunzipSync } from 'node:zlib';
import { InputError } from './schedule.mjs';

// Trivy templates receive the result targets. Keep package counts and only
// the vulnerability fields used by Patchplan.
const reportTemplate = `{"Results":[
{{- $first := true -}}
{{- range . -}}
  {{- if eq .Class "os-pkgs" -}}
    {{- if not $first }},{{ end -}}
    {{- $first = false -}}
    {"Class":"os-pkgs","PackageCount":{{ len .Packages }},"Vulnerabilities":[
    {{- range $index, $finding := .Vulnerabilities -}}
      {{- if $index }},{{ end -}}
      {{- dict "VulnerabilityID" $finding.VulnerabilityID
        "PkgName" $finding.PkgName "InstalledVersion" $finding.InstalledVersion
        "FixedVersion" $finding.FixedVersion "Severity" $finding.Severity
        "SeveritySource" $finding.SeveritySource "VendorSeverity" $finding.VendorSeverity
        "Status" $finding.Status "DataSource" $finding.DataSource.Name
        "Title" (trunc 240 $finding.Title) | toJson -}}
    {{- end -}}
    ]}
  {{- end -}}
{{- end -}}
]}`;

async function runScanner(binary,args,options,reportFile) {
  const report = await open(reportFile,'wx',0o600);
  try {
    return await new Promise((resolve,reject)=>{
      const child = spawn(binary,args,{...options,stdio:['ignore',report.fd,'pipe'],
        signal:AbortSignal.timeout(270000),killSignal:'SIGKILL'});
      let stderr = '';
      child.stderr.setEncoding('utf8');
      child.stderr.on('data',chunk=>{ stderr=(stderr+chunk).slice(-65536); });
      child.once('error',reject);
      child.once('close',code=>{
        if (code===0) resolve(stderr);
        else reject(Object.assign(new Error('Trivy exited unsuccessfully.'),{code,stderr}));
      });
    });
  } finally {
    await report.close();
  }
}
const packageTypes = {alpine:['alpine','apk'],debian:['debian','deb'],ubuntu:['ubuntu','deb'],
  rhel:['redhat','rpm'],rocky:['rocky','rpm'],almalinux:['alma','rpm'],'opensuse-leap':['opensuse.leap','rpm']};
const property = (name,value)=>({name:'aquasecurity:trivy:'+name,value});
const field = (value,max)=>typeof value==='string' && value.length<=max && /^[A-Za-z0-9._+~:%^-]*$/.test(value);

export function decodePackageEvidence(encoded) {
  try {
    if (typeof encoded!=='string' || encoded.length>960000 || !/^[A-Za-z0-9+/]+={0,2}$/.test(encoded)) throw new Error();
    const evidence = JSON.parse(gunzipSync(Buffer.from(encoded,'base64'),{maxOutputLength:8*1024*1024}).toString('utf8'));
    if (!field(evidence.distro,40) || !field(evidence.release,40) || !field(evidence.arch,40) ||
        !Array.isArray(evidence.packages) || evidence.packages.length>20000 ||
        !['complete','partial','unsupported','failed'].includes(evidence.state)) throw new Error();
    for (const row of evidence.packages) {
      if (!Array.isArray(row) || row.length!==7 || !field(row[0],160) || !row[0] || !field(row[1],160) || !row[1] ||
          !field(row[2],40) || !row[2] || !field(row[3],160) || !field(row[4],160) ||
          !field(row[5],160) || !/^\d{0,9}$/.test(row[6])) throw new Error();
    }
    if (evidence.runningKernel!==undefined && !field(evidence.runningKernel,160)) throw new Error();
    if (evidence.container!==undefined && !['','lxc','docker','podman','container'].includes(evidence.container)) throw new Error();
    return {runningKernel:evidence.runningKernel,...(evidence.container ? {container:evidence.container} : {}),
      distro:evidence.distro,release:evidence.release,arch:evidence.arch,state:evidence.state,packages:evidence.packages};
  } catch { throw new InputError('Invalid or oversized OS package inventory.'); }
}

export function makeSbom(evidence) {
  if (!Object.hasOwn(packageTypes,evidence.distro) || !evidence.release || !evidence.arch) return null;
  const [family,type] = packageTypes[evidence.distro];
  const components = evidence.packages.map(([name,version,arch,source,sourceVersion,sourceRelease,sourceEpoch])=>{
    const epochVersion = /^(\d+):(.+)$/.exec(version);
    const qualifiers = new URLSearchParams({arch,distro:family+'-'+evidence.release});
    if (epochVersion && epochVersion[1]!=='0') qualifiers.set('epoch',epochVersion[1]);
    const packageVersion = epochVersion?.[2] ?? version;
    const purl = 'pkg:'+type+'/'+encodeURIComponent(family)+'/'+encodeURIComponent(name)+'@'+encodeURIComponent(packageVersion)+'?'+qualifiers;
    return {type:'library','bom-ref':purl,name,version,purl,
      properties:[property('PkgID',name+'@'+version),property('PkgType',family),
        ...[['SrcName',source],['SrcVersion',sourceVersion],['SrcRelease',sourceRelease],['SrcEpoch',sourceEpoch]]
          .filter(([,value])=>value).map(([key,value])=>property(key,value))]};
  });
  const rootRef=randomUUID();
  return {$schema:'http://cyclonedx.org/schema/bom-1.5.schema.json',bomFormat:'CycloneDX',specVersion:'1.5',
    serialNumber:'urn:uuid:'+randomUUID(),version:1,
    metadata:{timestamp:new Date().toISOString(),component:{type:'application',name:'Patchplan host package inventory',
      'bom-ref':rootRef,properties:[property('SchemaVersion','2')]}},
    components:[{type:'operating-system',name:family,version:evidence.release,'bom-ref':'os',
      properties:[property('Class','os-pkgs'),property('Type',family)]},...components],
    dependencies:[{ref:rootRef,dependsOn:['os']},{ref:'os',dependsOn:components.map(item=>item['bom-ref'])}]};
}

async function scannerCA(directory, publicCA, extraCA) {
  try {
    await stat(publicCA);
  } catch {
    const error = new Error();
    error.code = 'TRIVY_PUBLIC_CA';
    throw error;
  }
  if (!extraCA) return publicCA;
  try {
    const metadata = await stat(extraCA);
    if (!metadata.isFile() || metadata.size>1024*1024) throw new Error();
    const pem = await readFile(extraCA,'utf8');
    const certificates=pem.match(/-----BEGIN CERTIFICATE-----[\s\S]*?-----END CERTIFICATE-----/g) ?? [];
    if (!certificates.length || certificates.some(cert=>!new X509Certificate(cert).ca)) throw new Error();
    const bundle = join(directory,'registry-ca.pem');
    await writeFile(bundle,(await readFile(publicCA,'utf8'))+'\n'+certificates.join('\n')+'\n',{mode:0o600});
    return bundle;
  } catch {
    const error = new Error();
    error.code = 'TRIVY_EXTRA_CA';
    throw error;
  }
}

function scanFailure(error) {
  const diagnostic = String(error.stderr ?? '');
  if (error.code==='TRIVY_PUBLIC_CA') return 'The container is missing its public CA certificate bundle. Rebuild or update the Patchplan image.';
  if (error.code==='TRIVY_EXTRA_CA') return 'The configured extra Trivy CA file is unreadable or does not contain valid PEM CA certificates.';
  if (error.code==='ENOSPC' || /no space left|disk quota exceeded/i.test(diagnostic)) {
    return 'Trivy ran out of space while writing its database or temporary files.';
  }
  if (error.code==='ENOENT') return 'The Trivy executable or its required runtime files are missing from the container.';
  if (['EACCES','EROFS'].includes(error.code) || /permission denied|read-only file system/i.test(diagnostic)) {
    return 'Trivy cannot access its cache or temporary directory. Check write permissions on the Patchplan data volume.';
  }
  if (/x509|certificate verify|certificate signed by unknown/i.test(diagnostic)) {
    return 'Trivy could not verify the registry TLS certificate. If a TLS proxy is used, mount its CA and set PATCHPLAN_TRIVY_CA_FILE.';
  }
  if (/too many requests|toomanyrequests|rate.limit|\b429\b/i.test(diagnostic)) {
    return 'The Trivy vulnerability database registry rate-limited the download.';
  }
  if (error.code==='ABORT_ERR' || /context deadline exceeded|i\/o timeout|timed out/i.test(diagnostic)) return 'The central Trivy scan or database download timed out.';
  if (/unknown flag|flag provided but not defined|unknown command/i.test(diagnostic)) return 'The installed Trivy executable does not support a required scan option.';
  if (/db update error|failed to download|no such host|connection refused|network is unreachable|server misbehaving|connection reset|dial tcp/i.test(diagnostic)) {
    return 'Trivy could not fetch the vulnerability database. Check DNS and outbound HTTPS from the Patchplan container.';
  }
  if (error.code==='TRIVY_REPORT_TOO_LARGE') return 'The Trivy JSON report exceeded the 128 MiB processing limit.';
  if (/sbom decode error|cyclonedx decode error|cannot decode sbom/i.test(diagnostic)) return 'Trivy could not read the generated CycloneDX package inventory.';
  if (error instanceof SyntaxError) return 'Trivy did not return valid JSON.';
  return 'Central Trivy scan failed'+(Number.isInteger(error.code)?' (exit code '+error.code+')':'')+'. Check the scanner and database access.';
}

function kernelPackage(distro, [name,version,arch,source]) {
  const rpmVersion = version.replace(/^\d+:/,'');
  if (distro==='ubuntu' || distro==='debian') {
    const runtime = /^linux-(?:image-(?:unsigned-)?|modules-(?:extra-)?)([0-9].*)$/.exec(name);
    if (runtime) return {release:runtime[1]};
    if (/^linux-(?:headers|kbuild|tools|libc-dev)(?:-|$)/.test(name) || source==='linux') return {scope:'build'};
  } else if (distro==='alpine') {
    const flavor = /^linux-(lts|virt|edge|hardened|vanilla|rpi(?:[0-9]+)?)/.exec(source || name);
    if (flavor && (source || name)===flavor[0]) {
      if (name!==(source || name)) return {scope:'build'};
      const release = /^(\d+\.\d+\.\d+)-r(\d+)$/.exec(version);
      return {release:release ? release[1]+'-'+release[2]+'-'+flavor[1] : ''};
    }
    if (name==='linux-headers') return {scope:'build'};
  } else if (distro==='opensuse-leap') {
    const flavor = /^kernel-(default|preempt|azure|rt|64kb)(?:-base)?$/.exec(name);
    if (flavor) {
      // Leap adds an RPM build suffix after the kernel release.
      return {release:rpmVersion.replace(/\.\d+$/,'')+'-'+flavor[1]};
    }
    if (/^(?:kernel-(?:devel|source|syms|macros|obs-build)|linux-glibc-devel)$/.test(name) ||
        /^kernel-.+-devel$/.test(name)) return {scope:'build'};
  } else {
    if (/^kernel(?:-(?:debug|rt|rt-debug))?(?:-core|-modules(?:-core|-extra)?|-uki-virt)?$/.test(name)) {
      return {release:rpmVersion+'.'+arch};
    }
    if (/^kernel-(?:(?:rt|debug|rt-debug)-)?(?:devel(?:-matched)?|headers|tools(?:-libs(?:-devel)?|-devel)?|abi-stablelists|rpm-macros)$/.test(name)) return {scope:'build'};
  }
  if (/^(?:kernel|linux)-(?:image|modules|lts|virt|default|rt|preempt|azure)(?:-|$)/.test(name)) return {scope:'unknown'};
  return {scope:'other'};
}

const scopeKey = (name,version) => JSON.stringify([name,version.replace(/^0:/,'')]);

function kernelScopes(evidence) {
  const classified = evidence.packages.map(row=>({name:row[0],version:row[1],
    ...kernelPackage(evidence.distro,row)}));
  const runningKernelMatched = classified.some(item=>item.release && item.release===evidence.runningKernel);
  const scopes = new Map(classified.map(item=>[
    scopeKey(item.name,item.version),
    item.scope ?? (item.release && runningKernelMatched
      ? item.release===evidence.runningKernel?'running':'other-kernel'
      : 'unknown')
  ]));
  return {scopes,runningKernelMatched};
}

export async function scanPackageEvidence(evidence,binary,cacheDir,{
  publicCA=process.env.SSL_CERT_FILE || '/etc/ssl/certs/ca-certificates.crt', extraCA=process.env.PATCHPLAN_TRIVY_CA_FILE
}={}) {
  const base = {os:[evidence.distro,evidence.release,evidence.arch].filter(Boolean).join(' '),
    findings:[],total:0,packages:evidence.packages.length,source:'central'};
  const sbom = makeSbom(evidence);
  if (evidence.state==='failed' || sbom && evidence.state!=='unsupported' && !evidence.packages.length) return {...base,status:'failed',reason:'The agent could not collect the OS package database.'};
  if (!sbom || evidence.state==='unsupported') return {...base,status:'unsupported',reason:'Distribution is outside central scan coverage.'};
  cacheDir = resolve(cacheDir);
  let directory;
  try {
    await mkdir(cacheDir,{recursive:true,mode:0o700});
    directory = await mkdtemp(join(cacheDir,'work-'));
    const sslCA = await scannerCA(directory,publicCA,extraCA);
    const file = join(directory,'host.json');
    await writeFile(file,JSON.stringify(sbom),{mode:0o600});
    const reportFile = join(directory,'report.json');
    const stderr = await runScanner(binary,['sbom','--cache-dir',cacheDir,'--scanners','vuln',
      '--pkg-types','os','--format','template','--template',reportTemplate,'--offline-scan','--list-all-pkgs','--ignorefile','/dev/null','--no-progress','--timeout','4m',file],
      {cwd:directory,
        env:{PATH:'/usr/bin:/bin',HOME:directory,TMPDIR:directory,SSL_CERT_FILE:sslCA,TRIVY_DISABLE_TELEMETRY:'true'}},reportFile);
    if ((await stat(reportFile)).size>128*1024*1024) {
      throw Object.assign(new Error('Trivy report too large.'),{code:'TRIVY_REPORT_TOO_LARGE'});
    }
    const scan = JSON.parse(await readFile(reportFile,'utf8'));
    const targets = (scan.Results ?? []).filter(row=>row.Class==='os-pkgs');
    const {scopes,runningKernelMatched} = kernelScopes(evidence);
    const vendorName=packageTypes[evidence.distro][0];
    const weights = ['CRITICAL','HIGH','MEDIUM','LOW','UNKNOWN'];
    const rank = severity=>weights.includes(severity)?weights.indexOf(severity):weights.length;
    const unique = new Map();
    for (const target of targets) {
      for (const row of target.Vulnerabilities ?? []) {
        if (!row.VulnerabilityID || !row.PkgName || !row.InstalledVersion) continue;
        const id=/^CVE-/i.test(row.VulnerabilityID)?row.VulnerabilityID.toUpperCase():row.VulnerabilityID;
        const key=JSON.stringify([id,scopeKey(row.PkgName,row.InstalledVersion)]);
        const existing=unique.get(key);
        const fixes=existing?.fixes ?? new Set();
        if (row.FixedVersion) fixes.add(row.FixedVersion);
        if (existing && rank(existing.finding.severity)<=rank(row.Severity)) continue;
        unique.set(key,{fixes,finding:{id,package:row.PkgName,installed:row.InstalledVersion,
          scope:scopes.get(scopeKey(row.PkgName,row.InstalledVersion)) ??
            (kernelPackage(evidence.distro,[row.PkgName,row.InstalledVersion,'','']).scope==='other'?'other':'unknown'),
          severity:row.Severity,severitySource:row.SeveritySource,status:row.Status,dataSource:row.DataSource,
          vendorSeverity:row.VendorSeverity?.[vendorName],vendorName,title:row.Title}});
      }
    }
    const findings=[...unique.values()].map(({finding,fixes})=>({...finding,fixed:[...fixes].sort().join(', ')}))
      .sort((a,b)=>rank(a.severity)-rank(b.severity));
    const uniqueCves=new Set(findings.filter(row=>/^CVE-/i.test(row.id)).map(row=>row.id)).size;
    const counts = {};
    const visible = [];
    for (const finding of findings) {
      const bucket = counts[finding.scope] ??= {rows:0,cves:new Set()};
      if (bucket.rows++<300) visible.push(finding);
      if (/^CVE-/i.test(finding.id)) bucket.cves.add(finding.id);
    }
    const scopeCounts = Object.fromEntries(Object.entries(counts).map(([scope,bucket])=>[scope,bucket.cves.size]));
    const detail = {runningKernel:evidence.runningKernel,container:evidence.container,runningKernelMatched,scopeCounts,findings:visible,total:findings.length,uniqueCves};
    const scanned = targets.reduce((sum,target)=>sum+(target.PackageCount ?? target.Packages?.length ?? 0),0);
    if (scan.Metadata?.OS?.EOSL || /unsupported (?:os|operating system)|(?:os|operating system).{0,80}(?:not supported|end.of.life)/i.test(stderr) ||
        !scanned) {
      return {...base,status:'unsupported',...detail,reason:'Trivy could not verify coverage for this OS release.'};
    }
    const incomplete = evidence.state==='partial' || scanned<evidence.packages.length;
    return {...base,status:incomplete?'partial':'completed',
      reason:incomplete?'Some installed packages could not be verified.':'',
      ...detail};
  } catch (error) {
    return {...base,status:'failed',reason:scanFailure(error)};
  } finally {
    if (directory) await rm(directory,{force:true,recursive:true}).catch(()=>{});
  }
}
