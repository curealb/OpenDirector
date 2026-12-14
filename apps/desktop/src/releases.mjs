export const officialRepository = "ThinkFlowLab/OpenDirector";
export const releasesUrl = `https://github.com/${officialRepository}/releases`;
export const stableTag = /^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;
const packageSuffixes = {
  mac: "mac-arm64-adhoc.dmg",
  windows: "win-x64-unsigned.exe",
};

export function compareVersions(a, b) {
  const left = a.split(".");
  const right = b.split(".");
  for (let i = 0; i < 3; i++) {
    if (left[i].length !== right[i].length) return left[i].length - right[i].length;
    if (left[i] !== right[i]) return left[i] < right[i] ? -1 : 1;
  }
  return 0;
}

export function stableReleases(entries) {
  return entries.filter(release =>
    release.draft === false && release.prerelease === false && stableTag.test(release.tag_name)
  ).sort((a, b) => compareVersions(b.tag_name.slice(1), a.tag_name.slice(1)));
}

export function installer(release, system) {
  const version = release.tag_name.split("-")[0];
  const name = `OpenDirector-${version}-${packageSuffixes[system]}`;
  return release.assets.find(item =>
    item.name === name && item.state === "uploaded" && Number.isSafeInteger(item.size) && item.size > 0
  );
}
