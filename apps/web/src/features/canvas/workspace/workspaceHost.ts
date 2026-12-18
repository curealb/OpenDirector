export function isLanWorkspace() {
  return document.querySelector('meta[name="opendirector-host"][content="lan"]') !== null;
}
