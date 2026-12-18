import { execFileSync } from 'node:child_process';
import { copyFileSync, cpSync, existsSync, readdirSync, rmSync } from 'node:fs';
import { join } from 'node:path';

const mediaLibrary = /^lib(avcodec|avdevice|avfilter|avformat|avutil|postproc|swresample|swscale)\.\d+\.dylib$/;

export function stageMacMediaLibraries(source, bin) {
  const arch = process.arch === 'arm64' ? 'arm64' : 'x86_64';
  const files = new Set(['ffmpeg', 'ffprobe']);
  for (const name of files) {
    const output = execFileSync('/usr/bin/otool', ['-arch', arch, '-L', join(source, name)], { encoding: 'utf8', stdio: 'pipe' });
    const links = output.trimEnd().split('\n').slice(1);
    if (!links.length) throw new Error(`${name} does not match the target architecture ${arch}`);
    for (const line of links) {
      const link = line.trim().split(' (compatibility version ')[0];
      if (link.startsWith('/usr/lib/') || link.startsWith('/System/Library/')) continue;
      const library = link.slice('@loader_path/'.length);
      if (!link.startsWith('@loader_path/') || !mediaLibrary.test(library)) {
        throw new Error(`${name} depends on an external library: ${link}`);
      }
      files.add(library);
    }
  }

  for (const name of readdirSync(bin)) {
    if (mediaLibrary.test(name) && !files.has(name)) rmSync(join(bin, name));
  }
  for (const name of files) {
    if (mediaLibrary.test(name)) copyFileSync(join(source, name), join(bin, name));
  }
  const licenses = join(bin, 'ffmpeg-licenses');
  rmSync(licenses, { force: true, recursive: true });
  if (existsSync(join(source, 'licenses'))) cpSync(join(source, 'licenses'), licenses, { recursive: true });
}
