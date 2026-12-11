const version = value => typeof value === 'string' && /^\d{1,9}(\.\d{1,9}){0,7}$/.test(value);
const normalize = value => value.trim().toLowerCase();
const applicationInventory = evidence=>Array.from(new Map(evidence.apps.map(app=>[JSON.stringify(app.map(normalize)),app])).values());
const field = value => typeof value === 'string' && value.trim().length > 0 && value.length <= 160;

export function decodeWindowsEvidence(input) {
  if (input?.platform==='windows' && input.failed===true) return {platform:'windows',failed:true};
  if (input?.platform !== 'windows' || !version(input.build) || !field(input.product) ||
      !Array.isArray(input.apps) || input.apps.length > 2000 ||
      !input.apps.every(app => Array.isArray(app) && app.length === 3 &&
        app.every(value => typeof value === 'string' && value.length <= 160) && field(app[1]))) {
    throw new Error('Invalid Windows inventory.');
  }
  return {platform:'windows', product:input.product, build:input.build, apps:input.apps};
}

export function windowsInventory(evidence) {
  if (evidence.failed) return {platform:'windows',source:'central',status:'failed',total:0,findings:[],
    reason:'The agent could not collect the Windows application inventory.'};
  const applications=applicationInventory(evidence).map(([publisher,name,installed])=>({publisher,name,installed}));
  return {platform:'windows',source:'central',status:'completed',os:evidence.product+' '+evidence.build,
    applications,packages:applications.length,total:0,findings:[]};
}

export function applicationKey(app) {
  const clean=value=>String(value??'').trim().toLowerCase().replace(/\s+/g,' ');
  const name=clean(app.name), version=clean(app.installed);
  const tokens=name.split(' ');
  // Some uninstall entries embed DisplayVersion as a separate word.
  const comparable=version && /^\d+(?:\.\d+)+$/.test(version) && tokens.length>1
    ? tokens.filter(token=>token!==version).join(' ') : name;
  return JSON.stringify([clean(app.publisher),comparable || name]);
}
