import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const installer = fileURLToPath(new URL('../install.mjs', import.meta.url));

test('desktop install preserves other bundles, supports upgrades and rejects a conflicting source', t => {
  const home = mkdtempSync('/tmp/inkfinch-dsh-');
  t.after(() => rmSync(home, {recursive: true, force: true}));
  const env = {HOME: home, DSH_HOME: join(home, '.dsh')};
  const desktop = join(env.DSH_HOME, 'profiles/desktop');
  const file = join(desktop, 'package.json');
  const original = {name: 'dsh-profile-desktop', private: true, dependencies: {other: '1.0.0'},
    dsh: {profile: {bundles: ['base', 'other']}}};
  mkdirSync(desktop, {recursive: true});
  writeFileSync(file, JSON.stringify(original));
  const install = () => execFileSync(process.execPath, [installer], {env, stdio: 'pipe'});
  install();
  const backups = join(home, '.local/share/inkfinch/backups');
  assert.deepEqual(JSON.parse(readFileSync(join(backups, readdirSync(backups)[0], 'package.json'))), original);
  install();
  const result = JSON.parse(readFileSync(file));
  assert.deepEqual(result.dsh.profile.bundles, ['base', 'other', 'dsh-inkfinch']);
  assert.equal(result.dependencies.other, '1.0.0');
  const installed = join(desktop, 'node_modules/dsh-inkfinch');
  const manifest = JSON.parse(readFileSync(join(installed, 'package.json')));
  assert.equal(manifest.name, 'dsh-inkfinch');
  for (const name of manifest.files) {
    assert.deepEqual(readFileSync(join(installed, name)), readFileSync(new URL('../' + name, import.meta.url)));
  }
  result.dependencies['dsh-inkfinch'] = 'another-source';
  writeFileSync(file, JSON.stringify(result));
  assert.throws(install, /未覆盖/);
  assert.deepEqual(JSON.parse(readFileSync(file)), result);
});
