import { BrowserWindow, dialog, ipcMain } from 'electron';
import { fileURLToPath } from 'node:url';
import { migrationMessages } from './migration-locale.mjs';

export function migrationWizard({ parent, host, getLocale, preferredProject, deferred, setDeferred, onPublished, onClose, log }) {
  let wizard;
  let opening = false;

  const send = (channel, value) => {
    if (wizard && !wizard.isDestroyed()) wizard.webContents.send(channel, value);
  };

  const localize = () => {
    const locale = getLocale();
    wizard?.setTitle(migrationMessages[locale].title);
    send('migration:locale', { locale, messages: migrationMessages[locale] });
  };

  const request = async (action, value) => {
    if (action === 'detect') return host.migration();
    if (action === 'status') return host.migration('/status');
    if (action === 'pause') return host.migration('/pause', {});
    if (action === 'start' && typeof value === 'boolean') {
      setDeferred(false);
      return host.migration('/start', { preferred: preferredProject() ?? null, retry: value });
    }
    if (action === 'later') setDeferred(true);
    else if (action === 'done') { if (value === true) onPublished(); }
    else return;
    wizard?.destroy();
  };

  ipcMain.handle('migration:action', async (event, action, value) => {
    if (!wizard || event.sender !== wizard.webContents || event.senderFrame !== wizard.webContents.mainFrame) return;
    try {
      return await request(action, value);
    } catch {
      log.write('Legacy migration request failed\n');
      return { error: 'unexpected' };
    }
  });

  async function open({ automatic = false } = {}) {
    if (wizard) {
      wizard.focus();
      return;
    }
    if (opening) return;
    opening = true;
    try {
      const active = await host.migration('/status');
      const detection = active.phase === 'running' ? null : await host.migration();
      const hasWork = detection?.total > 0 || detection?.settingsPending;
      if (detection && (!detection.enabled || (automatic && !detection.error && (!hasWork
          || (deferred() && !detection.interrupted))))) {
        if (detection.error) log.write(`Legacy migration detection failed (${detection.error})\n`);
        return;
      }

      wizard = new BrowserWindow({
        parent, modal: true, width: 640, height: 560, minWidth: 450, minHeight: 360, show: false,
        autoHideMenuBar: true, backgroundColor: '#1a1d24', title: migrationMessages[getLocale()].title,
        webPreferences: {
          preload: fileURLToPath(new URL('./migration-preload.cjs', import.meta.url)),
          nodeIntegration: false, contextIsolation: true, sandbox: true, webSecurity: true,
        },
      });
      const current = wizard;
      current.removeMenu();
      current.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
      current.webContents.on('will-navigate', event => event.preventDefault());
      current.on('close', event => {
        event.preventDefault();
        send('migration:closing');
      });
      current.on('closed', () => { wizard = undefined; onClose(); });
      await current.loadFile(fileURLToPath(new URL('./migration.html', import.meta.url)));
      localize();
      send('migration:opened', { detection, active });
      current.show();
    } catch {
      wizard?.destroy();
      log.write('Legacy migration wizard could not open\n');
      if (!automatic && !parent.isDestroyed()) {
        const copy = migrationMessages[getLocale()];
        await dialog.showMessageBox(parent, { type: 'error', message: copy.reasons.unexpected, buttons: [copy.close] });
      }
    } finally {
      opening = false;
    }
  }

  return { open, localize, destroy: () => wizard?.destroy() };
}
