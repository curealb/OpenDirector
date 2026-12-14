const CONTEXT =
  /((?<![A-Za-z])(?:api[ _-]?key|access[ _-]?key|secret(?:[ _-]?key)?|token|password|key|ak|sk|bearer|\u5bc6\u94a5|\u79d8\u94a5)\s*(?:\u662f|\u4e3a|is(?=\s)|[:：=]|(?<=bearer)\s)\s*)([A-Za-z0-9][A-Za-z0-9._\-/+=]{15,})/gi;
const URL_OR_TOKEN =
  /((?:\b(?:https?:\/\/|www\.|data:)|(?<![\w.-])[\w-]+(?:\.[\w-]+)+\/)[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]*)|[A-Za-z0-9][A-Za-z0-9_-]*[A-Za-z0-9]/gi;
const TOKEN = /[A-Za-z0-9][A-Za-z0-9_-]*[A-Za-z0-9]/g;
const PREFIX = /^[A-Za-z]{2,8}[-_]/;

const mixed = (value: string) => /[A-Za-z]/.test(value) && /\d/.test(value);
const longest = (value: string) =>
  value.split(/[-_]/).reduce((most, part) => Math.max(most, part.length), 0);

function prefixed(token: string): boolean {
  const body = token.replace(PREFIX, "");
  return body !== token && longest(body) >= 16 && body.replace(/[-_]/g, "").length >= 20 && mixed(body);
}

function looksLikeSecret(token: string): boolean {
  return prefixed(token) || token.split(/[-_]/).some((part) =>
    part.length >= 24 && /[A-Z]/.test(part) && /[a-z]/.test(part) && /\d/.test(part));
}

export function maskSecret(value: string): string {
  return value.length >= 12 ? `${value.slice(0, 4)}…${value.slice(-4)}` : `${value.slice(0, 2)}…`;
}

export function maskSecrets(text: string): string {
  return text
    .replace(CONTEXT, (match, label: string, value: string) =>
      /\d/.test(value) ? label + maskSecret(value) : match)
    .replace(URL_OR_TOKEN, (match, url?: string) => url
      ? url.replace(TOKEN, (token) => prefixed(token) ? maskSecret(token) : token)
      : looksLikeSecret(match) ? maskSecret(match) : match);
}
