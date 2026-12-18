import { constants } from 'node:fs';
import { access } from 'node:fs/promises';
import { dirname } from 'node:path';
import { changeCommand, comparableCommandPath, findCommand, inspectCommand, registerCommand } from './command.mjs';
import { resolveUserShellPath } from './environment.mjs';

const actionsByStatus = {
  missing: ['install', 'close'],
  installed: ['close', 'repair', 'remove'],
  outdated: ['repair', 'remove', 'close'],
  occupied: ['close'],
};

const messageByStatus = {
  missing: 'commandMissing',
  installed: 'commandInstalled',
  outdated: 'commandOutdated',
  occupied: 'commandOccupied',
};

export async function showCommandGuide({ show, text, destination, launcher, env = process.env, log }) {
  const options = { destination, launcher };
  const windows = process.platform === 'win32';
  try {
    const searchPath = windows
      ? Object.entries(env).find(([key]) => key.toLowerCase() === 'path')?.[1]
      : await resolveUserShellPath({ env, log });

    for (;;) {
      const state = await inspectCommand(options);
      const actions = actionsByStatus[state.status];
      const current = await findCommand(searchPath, env.PATHEXT);
      const selected = current && comparableCommandPath(current) === comparableCommandPath(destination);
      const detail = [
        `${text.commandDestination} ${destination}`,
        `${text.commandOnPath} ${current ?? (searchPath ? text.commandNotOnPath : text.commandPathUnknown)}`,
        state.entry?.target && `${text.commandTarget} ${state.entry.target}`,
        current && !selected && text.commandOtherOnPath,
        state.status === 'installed' && (selected ? text.commandTry : windows
          ? text.commandWindowsPath.replace('{directory}', dirname(destination)) : text.commandUnixPath),
      ].filter(Boolean);
      const { response } = await show({
        type: 'info',
        message: text[messageByStatus[state.status]],
        detail: detail.join('\n\n'),
        buttons: actions.map(action => text[action]),
        cancelId: actions.indexOf('close'),
        defaultId: actions.indexOf('close'),
        noLink: true,
      });
      const action = actions[response];
      if (!action || action === 'close') return;
      if (action === 'install') {
        await access(launcher, constants.X_OK);
        await registerCommand(options);
      } else await changeCommand(options, action, state);
    }
  } catch (error) {
    log?.write(`Terminal command guide failed: ${error.message}\n`);
    const recovery = error.message === 'command_recovery' ? error.cause.recovery : null;
    const detail = recovery
      ? text.commandRecovery.replace('{directory}', recovery)
      : ['command_changed', 'command_collision'].includes(error.message)
        ? text.commandChanged : text.commandOperationFailed;
    await show({ type: 'error', message: text.failed, detail, buttons: [text.close] });
  }
}
