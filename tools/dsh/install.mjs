// DSH CLI 不管理 desktop profile。离线安装本地组合包，不运行包管理器或第三方脚本。
import { copyFileSync, lstatSync, mkdirSync, mkdtempSync, readFileSync, readlinkSync,
  renameSync, symlinkSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const source = fileURLToPath(new URL('.', import.meta.url));
const { name, files } = JSON.parse(readFileSync(join(source, 'package.json'), 'utf8'));
const home = homedir();
const desktop = join(process.env.DSH_HOME || join(home, '.dsh'), 'profiles/desktop');
const manifest = join(desktop, 'package.json');
const modules = join(desktop, 'node_modules');
const link = join(modules, name);
const root = join(home, '.local/share/inkfinch');
const target = join(root, 'plugins', name);
const spec = `link:${target}`;
const stat = path => lstatSync(path, {throwIfNoEntry: false});

if (!stat(manifest)?.isFile()) throw new Error('请先启动一次 DSH 桌面版，完全退出后再安装');
const profile = JSON.parse(readFileSync(manifest, 'utf8'));
const bundles = profile.dsh?.profile?.bundles;
if (profile.name !== 'dsh-profile-desktop' || !Array.isArray(bundles)) throw new Error('无法识别 DSH 桌面配置');
profile.dependencies ??= {};
const previous = profile.dependencies[name];
if ((previous && previous !== spec) || (stat(link) && (!stat(link).isSymbolicLink() || readlinkSync(link) !== target)) ||
    (stat(target) && (!stat(target).isDirectory() || previous !== spec))) {
  throw new Error('已有其他来源的 dsh-inkfinch，未覆盖。请先核对安装来源');
}

mkdirSync(join(root, 'backups'), {recursive: true, mode: 0o700});
const backup = mkdtempSync(join(root, 'backups/dsh-'));
copyFileSync(manifest, join(backup, 'package.json'));
console.log('安装前的备份：', backup);
const staged = join(backup, 'new');
mkdirSync(staged, {mode: 0o700});
for (const file of ['package.json', ...files]) copyFileSync(join(source, file), join(staged, file));
mkdirSync(join(root, 'plugins'), {recursive: true, mode: 0o700});
mkdirSync(modules, {recursive: true, mode: 0o700});
if (stat(target)) renameSync(target, join(backup, name));
renameSync(staged, target);
if (!stat(link)) symlinkSync(target, link, 'dir');
profile.dependencies[name] = spec;
if (!bundles.includes(name)) bundles.push(name);
const temporary = `${manifest}.${process.pid}.tmp`;
writeFileSync(temporary, JSON.stringify(profile, null, 2) + '\n', {flag: 'wx', mode: 0o600});
renameSync(temporary, manifest);
console.log('已安装 dsh-inkfinch，重新打开 DSH 桌面版和墨雀后生效。');
