export const BAILIAN_REGIONS = [
  "cn-beijing",
  "ap-southeast-1",
  "ap-northeast-1",
  "eu-central-1",
  "us-east-1",
  "cn-hongkong",
] as const;

type BailianRegion = (typeof BAILIAN_REGIONS)[number];

export const BAILIAN_WORKSPACE_ID_PATTERN = "(?:llm|ws)-[a-z0-9]{1,59}";
const workspaceIdPattern = new RegExp(`^${BAILIAN_WORKSPACE_ID_PATTERN}$`);
const workspaceUrlPattern = /^https:\/\/([a-z0-9-]+)\.([a-z0-9-]+)\.maas\.aliyuncs\.com(?::443)?(?:\/api\/v1)?\/?$/;

export function bailianWorkspace(url: string): { id: string; region: BailianRegion } {
  const [, workspaceId = "", regionCode] = workspaceUrlPattern.exec(url) ?? [];
  const region = BAILIAN_REGIONS.find((option) => option === regionCode) ?? BAILIAN_REGIONS[0];
  return { id: workspaceIdPattern.test(workspaceId) ? workspaceId : "", region };
}

export function bailianWorkspaceUrl({ id, region }: ReturnType<typeof bailianWorkspace>): string {
  const workspaceId = id.trim();
  return workspaceIdPattern.test(workspaceId)
    ? `https://${workspaceId}.${region}.maas.aliyuncs.com/api/v1`
    : "";
}
