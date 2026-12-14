import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { stageMacMediaLibraries } from '../scripts/mac-media.mjs';

test('macOS tools share relocatable dependencies and switching to static removes stale media files', {
  skip: process.platform !== 'darwin',
}, t => {
  const root = mkdtempSync(join(tmpdir(), 'media bundle '));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const source = join(root, 'source');
  const bin = join(root, 'bin');
  mkdirSync(join(source, 'licenses'), { recursive: true });
  mkdirSync(bin);
  writeFileSync(join(source, 'licenses/NOTICE'), 'notice');
  writeFileSync(join(bin, 'libother.1.dylib'), 'unrelated');

  const compile = (name, input, ...args) => execFileSync('clang',
    ['-o', name, ...args, '-x', 'c', '-'], { cwd: source, input });
  const util = 'libavutil.58.dylib';
  const codec = 'libavcodec.60.dylib';
  const buildUtil = id => compile(util, 'int util(void) { return 42; }', '-dynamiclib', '-install_name', id);
  buildUtil('@loader_path/' + util);
  compile(codec, 'int util(void); int codec(void) { return util(); }',
    '-dynamiclib', '-install_name', '@loader_path/' + codec, util);
  compile('ffmpeg', 'int codec(void); int main(void) { return codec() != 42; }', codec);
  copyFileSync(join(source, 'ffmpeg'), join(source, 'ffprobe'));
  stageMacMediaLibraries(source, bin);
  for (const name of ['ffmpeg', 'ffprobe']) {
    copyFileSync(join(source, name), join(bin, name));
    execFileSync(join(bin, name));
  }
  assert.equal(readFileSync(join(bin, 'ffmpeg-licenses/NOTICE'), 'utf8'), 'notice');

  rmSync(join(source, util));
  assert.throws(() => stageMacMediaLibraries(source, bin), /libavutil/);
  buildUtil('/opt/homebrew/lib/' + util);
  assert.throws(() => stageMacMediaLibraries(source, bin), /homebrew/);

  rmSync(join(source, 'licenses'), { recursive: true });
  compile('ffmpeg', 'int main(void) { return 0; }');
  copyFileSync(join(source, 'ffmpeg'), join(source, 'ffprobe'));
  stageMacMediaLibraries(source, bin);
  for (const name of [codec, util, 'ffmpeg-licenses']) assert.ok(!existsSync(join(bin, name)));
  assert.equal(readFileSync(join(bin, 'libother.1.dylib'), 'utf8'), 'unrelated');
});
