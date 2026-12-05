// Fails CI if ka.json and en.json differ in keys or placeholders, or if a template uses an unknown key.
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';

const ka = JSON.parse(readFileSync('src/locales/ka.json', 'utf8'));
const en = JSON.parse(readFileSync('src/locales/en.json', 'utf8'));
const errors = [];
const placeholders = (s) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort().join(',');

for (const key of new Set([...Object.keys(ka), ...Object.keys(en)])) {
  if (!(key in ka)) errors.push(`missing in ka.json: ${key}`);
  else if (!(key in en)) errors.push(`missing in en.json: ${key}`);
  else if (placeholders(ka[key]) !== placeholders(en[key])) errors.push(`placeholders differ: ${key}`);
}

const files = [];
const walk = (dir) => {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) walk(path);
    else if (/\.(html|ts)$/.test(name) && !name.endsWith('.spec.ts')) files.push(path);
  }
};
walk('src/app');
for (const file of files) {
  for (const m of readFileSync(file, 'utf8').matchAll(/['"]([a-z]+(?:\.[a-zA-Z_]+)+)['"]\s*\|\s*t\b/g)) {
    if (!(m[1] in ka)) errors.push(`${file}: unknown key ${m[1]}`);
  }
}

if (errors.length) {
  console.error(errors.join('\n'));
  process.exit(1);
}
console.log(`i18n ok: ${Object.keys(ka).length} keys in ka + en`);
