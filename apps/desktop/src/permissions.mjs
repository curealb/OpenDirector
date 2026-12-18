import { ownedURL } from './host.mjs';

const granted = new Set(['clipboard-sanitized-write']);

export function permissionGranted(permission, requestingUrl) {
  if (!granted.has(permission)) return false;
  try {
    return ownedURL(requestingUrl);
  } catch {
    return false;
  }
}
