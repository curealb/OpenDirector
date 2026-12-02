export type LinkImportOutcome<Resource> = {
  status: "placed" | "cancelled" | "switched";
  resource: Resource;
};

export async function importLinkedVideo<Ref, Resource>(
  signal: AbortSignal | undefined,
  steps: {
    register: () => Promise<Ref>;
    resolve: (ref: Ref) => Promise<Resource>;
    sameDocument: () => boolean;
    place: (resource: Resource) => void;
  },
): Promise<LinkImportOutcome<Resource>> {
  const resource = await steps.resolve(await steps.register());
  if (!steps.sameDocument()) return { status: "switched", resource };
  if (signal?.aborted) return { status: "cancelled", resource };
  steps.place(resource);
  return { status: "placed", resource };
}
