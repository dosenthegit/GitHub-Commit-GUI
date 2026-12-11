import { mkdir, readFile, writeFile } from 'node:fs/promises';

const assets = {};
for (const [file, type] of [['index.html','text/html'],['app.js','application/javascript'],['model.js','application/javascript'],['auto-refresh.js','application/javascript'],['theme.js','application/javascript'],['styles.css','text/css'],['reports.html','text/html'],['package-inventory.js','application/javascript'],['package-inventory.html','text/html'],['vulnerabilities.html','text/html'],['vulnerabilities.js','application/javascript'],['reports.js','application/javascript'],['scheman.html','text/html'],['scheman.js','application/javascript'],['inventering.html','text/html'],['inventering.js','application/javascript'],['patchhantering.js','application/javascript']]) {
  const path = file === 'index.html' ? '/' : file.endsWith('.html') ? '/' + file.slice(0,-5) : '/' + file;
  assets[path] = { type: type + '; charset=utf-8', body: await readFile(new URL('../public/' + file, import.meta.url), 'utf8') };
  if (file === 'inventering.html') {
    assets['/patchhantering'] = assets[path];
    assets['/patches'] = assets[path];
  }
  if (file === 'scheman.html') assets['/schedules'] = assets[path];
}
const worker = await readFile(new URL('../worker/index.js', import.meta.url), 'utf8');
await mkdir(new URL('../dist/server/', import.meta.url), { recursive: true });
await writeFile(new URL('../dist/server/index.js', import.meta.url), 'const assets = ' + JSON.stringify(assets) + ';\n' + worker);
