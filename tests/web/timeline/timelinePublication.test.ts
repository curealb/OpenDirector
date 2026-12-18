import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  assetReference,
  CreationClient,
  CreationCommandError,
} from "../../../apps/web/src/backend/creationClient.ts";
import { timelineOutputItem, timelinePublication } from "../../../apps/web/src/backend/timelinePublication.ts";
import type {
  CommandReceipt,
  ProjectSnapshot,
} from "../../../apps/web/src/contracts/generated.ts";

test("timeline output selects the last visible render belonging to its source", () => {
  const snapshot = JSON.parse(
    readFileSync(new URL("../../fixtures/creation-project.json", import.meta.url), "utf8"),
  ) as ProjectSnapshot;
  const source = snapshot.canvasItems.find((item) => item.kind === "timeline")!;
  const video = snapshot.canvasItems.find((item) => item.kind === "video")!;
  const uploaded = snapshot.assets.find((asset) => asset.kind === "video")!;
  assert.ok(source.binding.role === "editor" && video.binding.role === "material");
  const editorId = source.binding.objectRef.id;
  const cases = [
    { name: "same source", matches: true },
    { name: "legacy without source item", sourceItemId: null, matches: true },
    { name: "another source item", sourceItemId: video.id, matches: false },
    { name: "another editor", editorDocumentId: video.id, matches: false },
    { name: "hidden", visible: false, matches: false },
    { name: "uploaded", provenanceSource: "upload" as const, matches: false },
    { name: "missing asset", missing: true, matches: false },
  ];
  for (const first of cases) {
    for (const last of cases) {
      const candidates = [first, last].map((entry) => {
        const asset = {
          ...uploaded,
          id: crypto.randomUUID(),
          provenance: {
            ...uploaded.provenance,
            source: entry.provenanceSource ?? "rendered" as const,
            editorDocumentId: entry.editorDocumentId ?? editorId,
            sourceItemId: entry.sourceItemId === undefined ? source.id : entry.sourceItemId,
          },
        };
        const item = {
          ...video,
          id: crypto.randomUUID(),
          visible: entry.visible ?? true,
          binding: { role: "material" as const, objectRef: assetReference(asset) },
        };
        return { item, asset: entry.missing ? [] : [asset] };
      });
      const expected = last.matches ? candidates[1]!.item : first.matches ? candidates[0]!.item : undefined;
      assert.equal(timelineOutputItem({
        ...snapshot,
        canvasItems: [source, ...candidates.map(({ item }) => item)],
        assets: candidates.flatMap(({ asset }) => asset),
      }, source.id), expected, `${first.name} then ${last.name}`);
    }
  }
});

for (const { outcome, explicitOutput } of [
  { outcome: "unknown", explicitOutput: false },
  { outcome: "conflict", explicitOutput: false },
  { outcome: "unknown", explicitOutput: true },
  { outcome: "conflict", explicitOutput: true },
] as const) {
  test(`timeline publication preserves its render basis after ${outcome} with ${explicitOutput ? "an explicit" : "an automatic"} output`, async () => {
    const snapshot = JSON.parse(
      readFileSync(
        new URL("../../fixtures/creation-project.json", import.meta.url),
        "utf8",
      ),
    ) as ProjectSnapshot;
    const item = snapshot.canvasItems.find(
      (entry) => entry.kind === "timeline",
    )!;
    assert.equal(item.binding.role, "editor");
    if (item.binding.role !== "editor")
      throw new Error("Expected fixture editor");
    const editorId = item.binding.objectRef.id;
    const editor = snapshot.editorDocuments.find(
      (entry) => entry.id === editorId,
    )!;
    const output = snapshot.assets.find((entry) => entry.kind === "video")!;
    const client = new CreationClient(snapshot.project.id);
    client.install(snapshot);
    client.assetForSource = () => output;
    const imported = { ...output, id: crypto.randomUUID() };
    const rendered = new Blob(["rendered video"], { type: "video/mp4" });
    let imports = 0;
    client.blob = async (assetId) => {
      assert.equal(assetId, output.id);
      return rendered;
    };
    client.importBlob = async (blob) => {
      assert.equal(blob, rendered);
      imports++;
      return assetReference(imported);
    };
    const target = explicitOutput ? snapshot.canvasItems.find((entry) => entry.kind === "video")! : undefined;
    const publish = timelinePublication(client, snapshot, item.id, undefined, target?.id);
    const commands: Parameters<CreationClient["command"]>[] = [];
    client.command = async (...args) => {
      commands.push(structuredClone(args));
      if (commands.length === 1 || outcome === "conflict") {
        if (outcome === "unknown") throw new TypeError("offline");
        throw new CreationCommandError({
          commandId: args[4]!,
          projectId: snapshot.project.id,
          inputFingerprint: "sha256:" + "0".repeat(64),
          status: "rejected",
          changed: [],
          jobIds: [],
          eventCursor: snapshot.eventCursor,
          issues: [
            {
              code: "revision_conflict",
              message: "Source changed",
              objectId: editor.id,
              field: null,
            },
          ],
        });
      }
      return { status: "applied" } as CommandReceipt;
    };
    const result = {
      kind: "video" as const,
      src: "blob:render",
      mimeType: "video/mp4",
      title: "Rendered text",
    };
    await assert.rejects(
      publish(result),
      outcome === "unknown" ? /offline/ : /Source changed/,
    );
    client.install({
      ...snapshot,
      eventCursor: snapshot.eventCursor + 1,
      editorDocuments: snapshot.editorDocuments.map((entry) =>
        entry.id === editor.id
          ? { ...entry, revision: entry.revision + 1 }
          : entry,
      ),
      canvasItems: snapshot.canvasItems.map((entry) =>
        entry.id === item.id
          ? { ...entry, locked: true, revision: entry.revision + 1 }
          : entry,
      ),
    });
    if (outcome === "conflict")
      await assert.rejects(publish(result), /Source changed/);
    else assert.equal(await publish(result), true);
    assert.deepEqual(commands[1], commands[0]);
    assert.equal(imports, 1, "publication retries reuse the fresh render import");
    const [type, payload, versions, , commandId] = commands[0]!;
    assert.equal(type, "timeline.publishRender");
    assert.ok("asset" in payload && payload.asset.assetId === imported.id);
    assert.equal(
      versions!.find((entry) => entry.objectType === "editor_document")!
        .revision,
      editor.revision,
    );
    assert.equal(
      versions!.find((entry) => entry.objectType === "canvas_item")!.revision,
      item.revision,
    );
    if (target) {
      assert.ok("outputId" in payload && payload.outputId === target.id);
      assert.ok("expectedOutputRevision" in payload && payload.expectedOutputRevision === target.revision);
      assert.ok(versions!.some((entry) =>
        entry.objectType === "canvas_item" && entry.id === target.id && entry.revision === target.revision));
    }
    assert.equal(typeof commandId, "string");
  });
}
