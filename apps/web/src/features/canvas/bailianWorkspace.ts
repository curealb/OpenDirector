export const BAILIAN_REGIONS = [
  "cn-beijing",
  "ap-southeast-1",
  "ap-northeast-1",
  "eu-central-1",
  "us-east-1",
  "cn-hongkong",
] as const;

export type BailianRegion = (typeof BAILIAN_REGIONS)[number];

const workspaceOrigin = /^https:\/\/((?:llm|ws)-[a-z0-9]{1,59})\.([a-z0-9-]+)\.maas\.aliyuncs\.com(?::443)?$/i;
const basePath = /^(?:\/compatible-mode\/v1|\/apps\/anthropic|\/api\/v1)?\/?$/;

export function bailianWorkspace(input: string): {
  id: string;
  region: BailianRegion;
  url: string;
} | null {
  const raw = input.trim();
  const pathStart = raw.indexOf("/", "https://".length);
  const origin = pathStart < 0 ? raw : raw.slice(0, pathStart);
  if (pathStart >= 0 && !basePath.test(raw.slice(pathStart))) return null;
  const match = workspaceOrigin.exec(origin);
  if (!match) return null;
  const id = match[1].toLowerCase();
  const region = BAILIAN_REGIONS.find((item) => item === match[2].toLowerCase());
  if (!region) return null;
  return { id, region, url: `https://${id}.${region}.maas.aliyuncs.com/api/v1` };
}
