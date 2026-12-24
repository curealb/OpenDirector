import test from "node:test";
import assert from "node:assert/strict";
import { applyCommand, createDocument, createNode } from "../../../apps/web/src/features/providers/model.ts";
import {
  generationContent,
  generationContentPatch,
  nodeReferenceAsset,
} from "../../../apps/web/src/features/canvas/generationReferenceContent.ts";
import { referenceContentCommand } from "../../../apps/web/src/features/canvas/generationReferenceEdit.ts";
import { currentReferences, referencePart } from "../../../apps/web/src/features/assistant/chatReferenceContent.ts";
import { referenceCandidates, assetOptionId } from "../../../apps/web/src/features/canvas/referenceCandidates.ts";
import { cutSelection, pasteFragment, ungroupSelection } from "../../../apps/web/src/features/canvas/operations.ts";
import { parseDocument, serializeDocument } from "../../../apps/web/src/features/canvas/storage.ts";
import {
  generationDefaults,
  generationReferenceIssue,
} from "../../../apps/web/src/features/canvas/generationCatalog.ts";
import { generationEditIdentity } from "../../../apps/web/src/features/canvas/generationSettings.ts";
import { fingerprint, fileName } from "../../../apps/web/src/backend/generation.ts";
import { uploadReferenceFile } from "../../../apps/web/src/backend/referenceUploads.ts";
import { referenceBudgetIssue, type ModelConfig } from "../../../apps/web/src/backend/rules.ts";
import { classifyImportFile, readEditorResource } from "../../../apps/web/src/features/media-tools/editorMedia.ts";
import { uploadIssue } from "../../../apps/web/src/features/library/uploadPolicy.ts";
import { assetDisplayName } from "../../../apps/web/src/features/library/assetNames.ts";
import {
  getActiveLocale,
  setActiveLocale,
} from "../../../apps/web/src/i18n/messages.ts";
import {
  insertMention,
  isCaretNavigationKey,
  mentionCategories,
  mentionDismissAfterEvent,
  mentionRange,
  slashRange,
  nodeMentionOptions,
} from "../../../apps/web/src/features/canvas/referenceMentions.ts";
import { canSourceReference, referenceMaterial } from "../../../apps/web/src/features/canvas/connectionPolicy.ts";
import {
  pendingCanvasReferences,
  pendingReferenceInsertion,
  samePendingReferences,
  sameStagedPendingReferences,
  suppressProgrammaticPendingReferences,
  unreferencedPendingItems,
} from "../../../apps/web/src/features/canvas/pendingCanvasReferences.ts";
import {
  batchCreationKinds,
  magneticSelectionPort,
  multiSelectionGeometry,
  planReferenceBatch,
  sourceReferencePreviews,
} from "../../../apps/web/src/features/canvas/selectionReferences.ts";

// Reference System
const fixture = () => {
  const source = createNode("image", undefined, {
    title: "Image",
    src: "data:image/png;base64,AA==",
    mediaRole: "asset",
  });
  const target = createNode("image", undefined, {
    title: "Target",
    prompt: "Before after",
  });
  const doc = { ...createDocument(), nodes: [source, target] };
  return { source, target, doc };
};

test("Reference System — fixture / applyCommand", () => {
  // cut detaches references and paste does not reconnect even an internal edge
  {
    const { doc, source, target } = fixture();
    const linked = applyCommand(
      doc,
      referenceContentCommand(doc, target.id, [
        { type: "text", text: "Keep this " },
        referencePart(nodeReferenceAsset(source)),
      ]),
    );
    const sourceOnly = cutSelection(linked, [source.id]);
    assert.equal(sourceOnly.document.edges.length, 0);
    assert.deepEqual(sourceOnly.document.nodes[0]?.data.promptContent, [
      { type: "text", text: "Keep this " },
    ]);
    const both = cutSelection(linked, [source.id, target.id]);
    assert.ok(both.fragment);
    const pasted = pasteFragment(both.document, both.fragment);
    assert.equal(pasted.document.edges.length, 0);
    assert.equal(pasted.ids.length, 2);
    assert.deepEqual(pasted.document.nodes.find((node) => node.type === "image" &&
      node.data.promptContent?.length)?.data.promptContent, [
      { type: "text", text: "Keep this " },
    ]);
  }
  // ungroup retains hidden reference identities and their parent hierarchy
  {
    const { doc, source, target } = fixture();
    const linked = applyCommand(
      doc,
      referenceContentCommand(doc, target.id, [
        referencePart(nodeReferenceAsset(source)),
      ]),
    );
    const cut = applyCommand(linked, { type: "hide-nodes", ids: [source.id] });
    assert.equal(cut.hiddenNodes?.[0]?.id, source.id);
    assert.equal(cut.edges[0]?.source, source.id);
    assert.equal(
      cut.nodes.find((node) => node.id === target.id)?.data.promptContent?.[0]
        ?.type,
      "reference",
    );
    const group = createNode("group");
    const grouped = {
      ...cut,
      nodes: [group, ...cut.nodes],
      hiddenNodes: cut.hiddenNodes!.map((node) => ({
        ...node,
        parentId: group.id,
      })),
    };
    const ungrouped = ungroupSelection(grouped, [group.id]);
    assert.ok(ungrouped.hiddenNodes?.some((node) => node.id === group.id));
    const saved = serializeDocument(ungrouped);
    assert.equal(saved.ok, true);
  }
  // inline insert/repeat/delete uses one relationship and preserves surrounding text
  {
    const { source, target, doc } = fixture();
    const part = referencePart(nodeReferenceAsset(source, crypto.randomUUID()));
    let next = applyCommand(
      doc,
      referenceContentCommand(doc, target.id, [
        { type: "text", text: "Before " },
        part,
        { type: "text", text: " after" },
      ]),
    );
    assert.equal(next.edges.length, 1);
    assert.equal(
      next.edges[0]!.id,
      part.type === "reference" && part.referenceId,
    );
    const repeat = [part, { type: "text" as const, text: " between " }, part];
    next = applyCommand(next, referenceContentCommand(next, target.id, repeat));
    assert.equal(next.edges.length, 1);
    next = applyCommand(next, referenceContentCommand(next, target.id, [part]));
    assert.equal(next.edges.length, 1);
    next = applyCommand(
      next,
      referenceContentCommand(next, target.id, [
        { type: "text", text: "Retained" },
      ]),
    );
    // Deleting a mention is a text edit. The connection stays until the reference
    // strip removes it, so the canvas never loses a source behind the user's back.
    assert.equal(next.edges.length, 1);
    assert.equal(next.nodes[1]!.data.prompt, "Retained");
    assert.deepEqual(next.nodes[1]!.data.promptMentions, []);
  }
  // canvas connections stay out of the draft and text edits never drop them
  {
    const { source, target, doc } = fixture();
    assert.deepEqual(
      generationContent(target, [source]).filter(
        (part) => part.type === "reference",
      ),
      [],
      "A connected source belongs in the reference strip, not in the draft",
    );
    const linked = applyCommand(doc, {
      type: "add-edge",
      edge: {
        id: "connection",
        source: source.id,
        target: target.id,
        intent: "generation_input",
      },
    });
    const typed = applyCommand(
      linked,
      referenceContentCommand(linked, target.id, [
        { type: "text", text: "只改文字" },
      ]),
    );
    assert.equal(typed.edges.length, 1);
    assert.equal(typed.nodes[1]!.data.prompt, "只改文字");
    assert.deepEqual(
      generationContent(typed.nodes[1]!, [source]).filter(
        (part) => part.type === "reference",
      ),
      [],
    );
    const unlinked = applyCommand(typed, {
      type: "remove-edges",
      ids: ["connection"],
    });
    assert.equal(unlinked.edges.length, 0);
    assert.equal(unlinked.nodes[1]!.data.prompt, "只改文字");
  }
});
test("disconnect clears every occurrence while hide preserves references and survives storage", () => {
  const { source, target, doc } = fixture();
  const part = referencePart(nodeReferenceAsset(source, crypto.randomUUID()));
  const linked = applyCommand(
    doc,
    referenceContentCommand(doc, target.id, [
      { type: "text", text: "Before " },
      part,
      part,
      { type: "text", text: " after" },
    ]),
  );
  const hidden = applyCommand(linked, { type: "hide-nodes", ids: [source.id] });
  assert.equal(hidden.nodes.length, 1);
  assert.equal(hidden.hiddenNodes?.[0]?.id, source.id);
  assert.equal(hidden.edges.length, 1);
  const saved = serializeDocument(hidden);
  assert.ok(saved.ok);
  if (!saved.ok) return;
  const reopened = parseDocument(saved.value);
  assert.ok(reopened.ok);
  if (!reopened.ok) return;
  assert.equal(
    generationContent(
      reopened.value.nodes[0]!,
      reopened.value.hiddenNodes ?? [],
    ).filter((p) => p.type === "reference").length,
    2,
  );
  const detached = applyCommand(linked, {
    type: "remove-edges",
    ids: [linked.edges[0]!.id],
  });
  assert.equal(detached.nodes[1]!.data.prompt, "Before  after");
  assert.deepEqual(detached.nodes[1]!.data.promptMentions, []);
});
test("Reference System — fixture", () => {
  // following source replacement updates inline identity; fixed versions remain fixed
  {
    const { source, target, doc } = fixture();
    const part = referencePart(nodeReferenceAsset(source, crypto.randomUUID()));
    const linked = applyCommand(
      doc,
      referenceContentCommand(doc, target.id, [part]),
    );
    const updated = applyCommand(linked, {
      type: "update-node",
      id: source.id,
      patch: { data: { title: "Renamed", src: "data:image/png;base64,AQ==" } },
    });
    assert.equal(updated.nodes[1]!.data.prompt, "@Renamed");
    assert.equal(updated.edges[0]!.id, linked.edges[0]!.id);
    const old = {
      type: "reference" as const,
      assetId: "old",
      nodeId: source.id,
      binding: "asset" as const,
      name: "Frozen",
      fingerprint: "old",
    };
    assert.deepEqual(
      currentReferences([old], [nodeReferenceAsset(updated.nodes[0]!)]),
      [old],
    );
  }
  // candidate inventory merges known ownership but never same-name independent sources
  {
    const { source } = fixture();
    const other = createNode("image", undefined, {
      title: source.data.title,
      src: source.data.src,
    });
    const asset = {
      id: "asset",
      nodeId: source.id,
      kind: "image",
      name: "File",
      type: "image/png",
      size: 1,
      fingerprint: "same",
    };
    const choices = referenceCandidates(
      [source, other],
      [asset, { ...asset, id: "old", nodeId: undefined, available: false }],
    );
    assert.equal(choices.length, 2);
    assert.notEqual(choices[0]!.id, choices[1]!.id);
  }
  // empty or over-capacity reference edits reject before publishing partial nodes or edges
  {
    const { doc, target } = fixture();
    const empty = createNode("image");
    const part = referencePart(nodeReferenceAsset(empty, crypto.randomUUID()));
    assert.throws(
      () => referenceContentCommand(doc, target.id, [part], [empty]),
      /内容为空/,
    );
    assert.equal(doc.edges.length, 0);
    assert.equal(doc.hiddenNodes, undefined);
    const video = {
      ...generationDefaults("video"),
      videoMode: "first-last" as const,
    };
    assert.match(
      generationReferenceIssue(
        createNode("video", undefined, { src: "video" }),
        video,
      )!,
      /首尾帧/,
    );
  }
});
test("structured content round-trips independently of names and plain typed labels invent no references", () => {
  const { source, target, doc } = fixture();
  const part = referencePart(nodeReferenceAsset(source, crypto.randomUUID()));
  const patch = generationContentPatch([
    part,
    { type: "text", text: " @typed" },
  ]);
  const saved = serializeDocument({
    ...doc,
    nodes: [source, { ...target, data: { ...target.data, ...patch } }],
  });
  assert.ok(saved.ok);
  if (!saved.ok) return;
  const read = parseDocument(saved.value);
  assert.ok(read.ok);
  if (!read.ok) return;
  assert.deepEqual(
    read.value.nodes[1]!.data.promptContent,
    patch.promptContent,
  );
  assert.equal(patch.promptMentions?.length, 1);
});

test("Reference System — copying targets preserves external sources and remaps internal and repeated fixed references", async () => {
  // copying targets preserves external sources and remaps internal and repeated fixed references
  {
    const { copySelection, pasteFragment } =
      await import("../../../apps/web/src/features/canvas/operations.ts");
    const { source, target, doc } = fixture();
    const part = referencePart(nodeReferenceAsset(source, crypto.randomUUID()));
    const linked = applyCommand(
      doc,
      referenceContentCommand(doc, target.id, [part, part]),
    );
    const external = pasteFragment(linked, copySelection(linked, [target.id]), {
      x: 10,
      y: 10,
    });
    const copied = external.document.nodes.at(-1)!;
    const edges = external.document.edges.filter(
      (edge) => edge.target === copied.id,
    );
    assert.equal(edges.length, 1);
    assert.equal(edges[0]!.source, source.id);
    assert.equal(copied.data.promptMentions?.[0]?.referenceId, edges[0]!.id);
    const internal = pasteFragment(
      linked,
      copySelection(linked, [source.id, target.id]),
      { x: 10, y: 10 },
    );
    const pair = internal.document.nodes.slice(-2);
    assert.equal(
      pair[1]!.data.promptContent?.find((p) => p.type === "reference")?.nodeId,
      pair[0]!.id,
    );
    const fixed = {
      type: "reference" as const,
      assetId: "asset",
      binding: "asset" as const,
      referenceId: crypto.randomUUID(),
      name: "Fixed",
      fingerprint: "frozen",
    };
    const pinned = {
      ...target,
      data: { ...target.data, ...generationContentPatch([fixed, fixed]) },
    };
    const pasted = pasteFragment(
      { ...doc, nodes: [source, pinned] },
      copySelection({ ...doc, nodes: [source, pinned] }, [target.id]),
      { x: 0, y: 0 },
    );
    const refs = pasted.document.nodes
      .at(-1)!
      .data.promptContent!.filter((p) => p.type === "reference");
    assert.equal(refs.length, 2);
    assert.equal(refs[0]!.referenceId, refs[1]!.referenceId);
    assert.notEqual(refs[0]!.referenceId, fixed.referenceId);
  }
  // speech uses only authored text even when historical context remains in its document
  {
    const { generationPrompt } =
      await import("../../../apps/web/src/features/canvas/generationReferenceContent.ts");
    const source = fixture().source;
    const content = [
      referencePart(nodeReferenceAsset(source)),
      { type: "text" as const, text: "\nRead this\nNext line" },
    ];
    const audio = createNode("audio", undefined, generationContentPatch(content));
    assert.equal(generationPrompt(audio), "Read this\nNext line");
    assert.equal(
      generationPrompt(
        createNode("audio", undefined, generationContentPatch([content[0]!])),
      ),
      "",
    );
  }
  // provider inputs follow first inline occurrence rather than source placement order
  {
    const { incomingReferenceNodes } =
      await import("../../../apps/web/src/features/canvas/generationReferenceContent.ts");
    const { doc, source, target } = fixture();
    const other = createNode("image", undefined, {
      title: "Image",
      src: "other",
    });
    const document = { ...doc, nodes: [source, other, target] };
    const content = [
      referencePart(nodeReferenceAsset(other, crypto.randomUUID())),
      referencePart(nodeReferenceAsset(source, crypto.randomUUID())),
    ];
    const linked = applyCommand(
      document,
      referenceContentCommand(document, target.id, content),
    );
    assert.deepEqual(
      incomingReferenceNodes(linked, target.id).map((node) => node.id),
      [other.id, source.id],
    );
    const withHiddenSource = {
      ...linked,
      nodes: linked.nodes.filter((node) => node.id !== other.id),
      hiddenNodes: [other],
    };
    assert.deepEqual(
      incomingReferenceNodes(withHiddenSource, target.id).map((node) => node.id),
      [source.id],
    );
    assert.deepEqual(
      incomingReferenceNodes(withHiddenSource, target.id, true).map((node) => node.id),
      [other.id, source.id],
    );
  }
  // first/last frame editing fills explicit slots and rejects the third source atomically
  {
    const images = [0, 1, 2].map((i) =>
      createNode("image", undefined, { title: `Frame ${i}`, src: `frame-${i}` }),
    );
    const target = createNode("video", undefined, {
      settings: { ...generationDefaults("video"), videoMode: "first-last" },
    });
    const doc = { ...createDocument(), nodes: [...images, target] };
    const parts = images.map((image) =>
      referencePart(nodeReferenceAsset(image, crypto.randomUUID())),
    );
    const linked = applyCommand(
      doc,
      referenceContentCommand(doc, target.id, parts.slice(0, 2)),
    );
    assert.equal(linked.edges.length, 2);
    assert.equal(
      linked.nodes.at(-1)!.data.settings?.firstFrameNodeId,
      images[0]!.id,
    );
    assert.equal(
      linked.nodes.at(-1)!.data.settings?.lastFrameNodeId,
      images[1]!.id,
    );
    assert.throws(
      () => referenceContentCommand(linked, target.id, parts),
      /最多连接 2/,
    );
    assert.equal(linked.edges.length, 2);
  }
});

test("text context and subject resources use the same type rules as actual model inputs", async () => {
  const { generationActiveReferences } =
    await import("../../../apps/web/src/features/canvas/generationCatalog.ts");
  const text = createNode("text", undefined, { text: "Instructions" });
  assert.equal(
    generationReferenceIssue(text, generationDefaults("image")),
    null,
  );
  const frame = {
    ...generationDefaults("video"),
    videoMode: "first-last" as const,
  };
  assert.equal(generationReferenceIssue(text, frame), null);
  assert.equal(generationActiveReferences(frame, [text])[0]?.node.id, text.id);
  const subject = createNode("subject", undefined, {
    subject: {
      description: "",
      category: "person",
      main: { id: "main", title: "Main", kind: "video", src: "main.mp4" },
      auxiliaries: [
        { id: "aux", title: "Portrait", kind: "image", src: "portrait.png" },
      ],
    },
  });
  assert.equal(
    generationReferenceIssue(subject, generationDefaults("image")),
    null,
  );
  assert.notEqual(generationReferenceIssue(subject, frame), null);
});

// Reference Parity
test("Reference Parity — direct replacement preserves type; global, subject and timeline uploads use their own rules", async () => {
  // direct replacement preserves type; global, subject and timeline uploads use their own rules
  {
    for (const target of ["image", "video", "audio", "text"] as const)
      for (const uploaded of ["image", "video", "audio", "text"] as const)
        assert.equal(
          uploadIssue(uploaded, "replace", target) === null,
          target === uploaded,
        );
    assert.equal(uploadIssue("video", "create"), null);
    assert.equal(uploadIssue("video", "subject-main"), null);
    assert.ok(uploadIssue("video", "subject-auxiliary"));
    assert.ok(uploadIssue("text", "timeline"));
  }
  // text imports decode UTF-8, retain real bytes, reject binary and survive storage
  {
    const file = new File(["\uFEFF中文参考"], "notes.md", {
      type: "application/octet-stream",
    });
    assert.equal(classifyImportFile(file).kind, "text");
    const resource = await readEditorResource(file);
    assert.equal(resource.text, "中文参考");
    assert.equal(resource.byteSize, file.size);
    await assert.rejects(
      readEditorResource(new File([new Uint8Array([255, 254])], "invalid.txt")),
    );
    await assert.rejects(readEditorResource(new File(["a\0b"], "binary.md")));
    const node = createNode("text", undefined, {
      text: resource.text,
      byteSize: resource.byteSize,
    });
    const serialized = serializeDocument({ ...createDocument(), nodes: [node] });
    assert.ok(serialized.ok);
    const parsed = parseDocument(serialized.value);
    assert.ok(parsed.ok);
    assert.equal(parsed.value.nodes[0]!.data.byteSize, file.size);
  }
  // canonical metadata distinguishes two owners and subject roles when following versions
  {
    const base = {
      id: "same",
      name: "name",
      kind: "image",
      type: "image/png",
      size: 20,
      fingerprint: "v1",
      available: true,
    };
    const main = { ...base, nodeId: "subject", sourceRole: "main" };
    const voice = {
      ...base,
      nodeId: "subject",
      sourceRole: "voice",
      id: "voice",
      fingerprint: "voice-v1",
    };
    const body = currentReferences(
      [referencePart(main), referencePart(voice)],
      [voice, { ...main, id: "new", fingerprint: "v2" }],
    );
    assert.equal(body[0]!.type === "reference" && body[0]!.assetId, "new");
    assert.equal(body[1]!.type === "reference" && body[1]!.assetId, "voice");
    const other = { ...base, nodeId: "other" };
    const choices = referenceCandidates([], [main, other]);
    assert.equal(new Set(choices.map((option) => option.id)).size, 2);
    assert.notEqual(assetOptionId(main), assetOptionId(other));
  }
  // one budget validates bytes and expanded subjects, including pinned virtual nodes
  {
    const config = {
      kind: "image",
      inputRules: {
        allowedKinds: ["image"],
        maxImages: 1,
        maxVideos: 0,
        maxAudios: 0,
        imageBytes: 10,
        requestBytes: 15,
      },
    } as ModelConfig;
    const image = createNode("image", undefined, { src: "image", byteSize: 11 });
    assert.match(referenceBudgetIssue([image], config)!, /大小限制/);
    image.data.byteSize = 8;
    const pin = { ...image, id: "pinned:asset" };
    assert.match(referenceBudgetIssue([image, pin], config)!, /预算/);
    const subject = createNode("subject", undefined, {
      subject: {
        category: "character",
        description: "",
        main: {
          id: "main",
          kind: "image",
          title: "main",
          src: "image",
          byteSize: 11,
        },
        auxiliaries: [],
      },
    });
    assert.match(referenceBudgetIssue([subject], config)!, /大小限制/);
  }
  // upload source reuse requires an explicit choice for equal content and cancels without writes
  {
    const oldFetch = globalThis.fetch;
    const file = new File(["source"], "source.md", { type: "text/markdown" });
    const digest = await fingerprint(file);
    let writes = 0,
      choices = 0;
    const asset = {
      id: "asset",
      name: "source.md",
      kind: "text",
      type: "text/markdown",
      size: file.size,
      fingerprint: digest,
    };
    globalThis.fetch = async (url, init) => {
      if (init?.method === "PUT") {
        writes++;
        throw new Error("must not upload again");
      }
      const path = String(url);
      if (path.endsWith("/reference-catalog"))
        return Response.json([
          { ...asset, available: true, nodeId: "a", nodeTitle: "A" },
          { ...asset, available: true, nodeId: "b", nodeTitle: "B" },
        ]);
      if (path.endsWith("/assets/asset/content")) return new Response(file);
      throw new Error(path);
    };
    try {
      const chosen = await uploadReferenceFile(
        "project",
        file,
        new AbortController().signal,
        async (matches) => {
          choices++;
          assert.equal(matches.length, 2);
          return matches[1]!;
        },
      );
      assert.equal(chosen.nodeId, "b");
      assert.equal(choices, 1);
      assert.equal(writes, 0);
      await assert.rejects(
        uploadReferenceFile(
          "project",
          file,
          new AbortController().signal,
          async () => {
            throw new DOMException("cancel", "AbortError");
          },
        ),
        { name: "AbortError" },
      );
      assert.equal(writes, 0);
    } finally {
      globalThis.fetch = oldFetch;
    }
  }
});

test("Reference Parity — createNode", () => {
  // pinned tokens never inherit an owner's following edge
  {
    const source = createNode("image", undefined, {
      src: "image",
      mediaRole: "asset",
    });
    const target = createNode("image");
    const part = referencePart({
      id: "canonical",
      nodeId: source.id,
      name: "Pinned",
      kind: "image",
      type: "image/png",
      size: 1,
      fingerprint: "v1",
      binding: "asset",
    });
    assert.equal(part.type === "reference" && part.nodeId, undefined);
    const document = { ...createDocument(), nodes: [source, target] };
    const change = referenceContentCommand(document, target.id, [part]);
    assert.equal(
      change.type === "batch" &&
        change.commands.some((command) => command.type === "add-edge"),
      false,
    );
  }
  // source canonicalization acknowledgements do not cancel uploads, actual intent edits do
  {
    const node = createNode("image");
    const part = {
      type: "reference" as const,
      nodeId: "source",
      referenceId: "relation",
      assetId: "node:source",
      name: "Display name",
      fingerprint: "source:synthetic",
    };
    const before = generationEditIdentity(node, [
      part,
      { type: "text", text: "prompt" },
    ]);
    const canonical = {
      ...part,
      assetId: "canonical",
      name: "Canonical name",
      fingerprint: "sha256:canonical",
    };
    assert.equal(
      generationEditIdentity(node, [canonical, { type: "text", text: "prompt" }]),
      before,
    );
    assert.notEqual(
      generationEditIdentity(node, [
        canonical,
        { type: "text", text: "changed" },
      ]),
      before,
    );
    assert.notEqual(
      generationEditIdentity(
        { ...node, data: { ...node.data, title: "Changed target" } },
        [canonical],
      ),
      before,
    );
  }
});

// Reference Mentions
test("Reference Mentions — asset labels collapse repeated media extensions but retain independent identities", () => {
  // asset labels collapse repeated media extensions but retain independent identities
  {
    for (const [name, expected] of [
      ["原版.mp4.mp4", "原版.mp4"],
      ["女王.jpg.jpg.jpg", "女王.jpg"],
      ["女王.JPG.jpg", "女王.JPG"],
      ["notes.v1.md", "notes.v1.md"],
      ["archive.tar.gz", "archive.tar.gz"],
    ])
      assert.equal(assetDisplayName(name!), expected);
    const assets = ["first", "second"].map((id) => ({
      id,
      name: "女王.jpg.jpg",
      kind: "image",
      type: "image/jpeg",
      size: 1,
      fingerprint: id,
    }));
    const choices = referenceCandidates([], assets);
    assert.deepEqual(
      choices.map((choice) => choice.title),
      ["女王.jpg", "女王.jpg"],
    );
    assert.equal(new Set(choices.map((choice) => choice.id)).size, 2);
    assert.equal(assets[0]!.name, "女王.jpg.jpg");
  }
  // reference uploads add an extension once even when the node title includes it
  {
    assert.equal(fileName("原版.mp4", "mp4"), "原版.mp4");
    assert.equal(fileName("女王.jpg.jpg", "jpg"), "女王.jpg");
    assert.equal(fileName("女王.JPG", "jpg"), "女王.jpg");
    assert.equal(fileName("原版", "mp4"), "原版.mp4");
  }
  // a bare @ opens references; typing after it closes, and backspacing reopens
  {
    const text = "参考 @";
    assert.deepEqual(mentionRange(text, text.length), { start: 3, end: 4 });
    for (const suffix of ["x", "主", " ", "\n"]) {
      const edited = text + suffix;
      assert.equal(mentionRange(edited, edited.length), null);
      const backspaced = edited.slice(0, -suffix.length);
      assert.deepEqual(mentionRange(backspaced, backspaced.length), {
        start: 3,
        end: 4,
      });
    }
    // A second @ moves the mention to the newer one instead of closing it.
    assert.deepEqual(mentionRange(`${text}@`, text.length + 1), {
      start: 4,
      end: 5,
    });
    // Typing an @ straight after letters, digits or symbols must open references
    // too: no separating space is required.
    for (const value of ["name@", "a.b@", "user+tag@", "50%@", "@@", "asd@"])
      assert.deepEqual(mentionRange(value, value.length), {
        start: value.length - 1,
        end: value.length,
      });
    assert.equal(mentionRange("@", 0, 1), null);
    assert.deepEqual(mentionRange("@后文", 1), { start: 0, end: 1 });
    assert.deepEqual(mentionRange("中文@", 3), { start: 2, end: 3 });
  }
  // reference insertion replaces only the caret range and keeps surrounding text
  {
    const next = insertMention("前 @ 后", { start: 2, end: 3 }, "主角");
    assert.equal(next.value, "前 @主角  后");
    assert.equal(next.caret, 6);
    assert.equal(
      insertMention("前后", { start: 1, end: 1 }, "图片").value,
      "前@图片 后",
    );
    assert.equal(
      insertMention("替换我", { start: 0, end: 3 }, "视频").value,
      "@视频 ",
    );
  }
  {
    const image = createNode("image", undefined, {
      title: "图片一",
      src: "data:image/png;base64,AA==",
    });
    const subject = createNode("subject", undefined, {
      title: "主角",
      subject: {
        description: "",
        category: "person",
        auxiliaries: [],
        main: { id: "main", title: "肖像", kind: "image", src: image.data.src },
      },
    });
    const text = createNode("text", undefined, { text: "参考正文" });
    const missing = createNode("audio", undefined, {
      src: "missing",
      assetState: "missing",
    });
    const blank = createNode("video", undefined, { title: "空白视频" });
    const options = nodeMentionOptions(
      [
        image,
        subject,
        text,
        missing,
        blank,
        createNode("timeline"),
      ],
      (node) => (node.type === "text" ? "模型不支持" : null),
    );
    assert.deepEqual(
      options.map((option) => option.kind),
      ["image", "subject", "text", "video"],
    );
    assert.equal(options[1]!.thumbnail, image.data.src);
    assert.equal(options[2]!.disabledReason, "模型不支持");
    assert.match(options[3]!.disabledReason!, /尚无已保存/);
    const imageBlank = createNode("image", undefined, { title: "空白图片" });
    assert.match(
      nodeMentionOptions([imageBlank])[0]!.disabledReason!,
      /尚无已保存/,
    );
    imageBlank.data.src = "data:image/png;base64,AA==";
    assert.equal(nodeMentionOptions([imageBlank])[0]!.disabledReason, null);
    assert.deepEqual(mentionCategories(options), ["all", "image", "subject"]);
    assert.deepEqual(mentionCategories([]), ["all"]);
  }
});


test("Reference Mentions — connected sources sort first with their marker while chat candidates stay unchanged", () => {
  const image = (src: string) =>
    createNode("image", undefined, { title: "女王.jpg", src });
  const subject = (src: string) =>
    createNode("subject", undefined, {
      title: "主角",
      subject: {
        description: "",
        category: "person",
        auxiliaries: [],
        main: { id: "main", title: "肖像", kind: "image", src },
      },
    });
  const imageA = image("a"), imageB = image("b"), imageC = image("c");
  const videoA = createNode("video", undefined, { title: "视频", src: "video-a" });
  const videoB = createNode("video", undefined, { title: "视频", src: "video-b" });
  const audio = createNode("audio", undefined, { title: "音频", src: "audio" });
  const text = createNode("text", undefined, { title: "文本", text: "正文" });
  const subjectNode = subject("subject");
  const nodes = [
    imageA, imageB, imageC, videoA, videoB, audio, text, subjectNode,
  ];
  const connected = new Set([
    imageB.id, videoB.id, audio.id, text.id, subjectNode.id,
  ]);
  const original = getActiveLocale();
  try {
    setActiveLocale("zh-CN");
    const choices = referenceCandidates(nodes, [], () => null, connected);
    assert.deepEqual(
      choices.map((choice) => choice.id),
      [
        `node:${imageB.id}`,
        `node:${videoB.id}`,
        `node:${audio.id}`,
        `node:${text.id}`,
        `node:${subjectNode.id}`,
        `node:${imageA.id}`,
        `node:${imageC.id}`,
        `node:${videoA.id}`,
      ],
    );
    assert.equal(new Set(choices.map((choice) => choice.id)).size, nodes.length);
    assert.deepEqual(
      choices.filter((choice) => choice.kind === "image").map((choice) => choice.title),
      ["女王.jpg", "女王.jpg", "女王.jpg"],
    );
    assert.equal(
      choices.find((choice) => choice.id === `node:${imageB.id}`)!.connected,
      true,
    );
    assert.equal(
      choices.find((choice) => choice.id === `node:${imageA.id}`)!.connected,
      undefined,
    );
    assert.equal(
      choices.find((choice) => choice.id === `node:${imageB.id}`)!.detail,
      "图片 · 画布素材",
    );
    assert.equal(
      choices.find((choice) => choice.id === `node:${imageA.id}`)!.detail,
      "图片 · 画布素材",
    );
    assert.equal(
      choices.find((choice) => choice.id === `node:${videoB.id}`)!.connected,
      true,
    );
    assert.equal(
      choices.find((choice) => choice.id === `node:${videoB.id}`)!.detail,
      "视频 · 画布素材",
    );
    assert.deepEqual(mentionCategories(choices), [
      "all", "image", "video", "audio", "text", "subject",
    ]);

    setActiveLocale("en-US");
    const english = referenceCandidates(nodes, [], () => null, connected);
    assert.equal(
      english.find((choice) => choice.id === `node:${imageB.id}`)!.connected,
      true,
    );
    assert.equal(
      english.find((choice) => choice.id === `node:${imageB.id}`)!.detail,
      "Images · Canvas media",
    );
    assert.equal(
      english.find((choice) => choice.id === `node:${imageA.id}`)!.detail,
      "Images · Canvas media",
    );
    assert.equal(
      english.find((choice) => choice.id === `node:${videoB.id}`)!.detail,
      "Video · Canvas media",
    );

    setActiveLocale("zh-CN");
    const chat = referenceCandidates(nodes, []);
    assert.deepEqual(
      chat.map((choice) => choice.id),
      nodes.map((node) => `node:${node.id}`),
    );
    assert.ok(
      chat.every(
        (choice) =>
          choice.detail.endsWith(" · 画布素材") &&
          !choice.detail.includes("已连接") &&
          choice.connected === undefined,
      ),
    );
    assert.equal(new Set(chat.map((choice) => choice.id)).size, nodes.length);
  } finally {
    setActiveLocale(original);
  }
});

test("Reference Mentions — connected picker priority follows live generation input edges only", async () => {
  const { incomingReferenceNodes } =
    await import("../../../apps/web/src/features/canvas/generationReferenceContent.ts");
  const { doc, source, target } = fixture();
  const live = createNode("image", undefined, {
    title: source.data.title,
    src: "live",
  });
  const pinned = createNode("image", undefined, {
    title: source.data.title,
    src: "pinned",
  });
  const history = createNode("image", undefined, {
    title: source.data.title,
    src: "history",
  });
  const document = {
    ...doc,
    nodes: [pinned, live, history, target],
    edges: [
      {
        id: "pinned",
        source: pinned.id,
        target: target.id,
        intent: "generation_input" as const,
        referenceBinding: "pinned" as const,
      },
      {
        id: "live",
        source: live.id,
        target: target.id,
        intent: "generation_input" as const,
      },
      {
        id: "history",
        source: history.id,
        target: target.id,
        intent: "post_edit_result" as const,
      },
    ],
  };
  const original = getActiveLocale();
  try {
    setActiveLocale("zh-CN");
    const incoming = incomingReferenceNodes(document, target.id);
    assert.deepEqual(incoming.map((node) => node.id), [live.id]);
    const choices = referenceCandidates(
      document.nodes,
      [],
      () => null,
      new Set(incoming.map((node) => node.id)),
    );
    assert.deepEqual(
      choices.map((choice) => choice.id),
      [`node:${live.id}`, `node:${pinned.id}`, `node:${history.id}`, `node:${target.id}`],
    );
    assert.equal(new Set(choices.map((choice) => choice.id)).size, 4);
    assert.equal(choices[0]!.connected, true);
    assert.equal(choices[1]!.connected, undefined);
    assert.equal(choices[2]!.connected, undefined);
    assert.equal(choices[3]!.connected, undefined);
    assert.match(choices[3]!.disabledReason!, /尚无已保存/);
    assert.equal(choices[0]!.detail, "图片 · 画布素材");
    assert.equal(choices[1]!.detail, "图片 · 画布素材");
    assert.equal(choices[2]!.detail, "图片 · 画布素材");
  } finally {
    setActiveLocale(original);
  }
});

test("Reference Mentions — skill slash commands follow the caret after text and atomic references", () => {
  // skill slash commands follow the caret after text and atomic references
  {
    assert.deepEqual(slashRange("\ufffc\ufffc /character", 13), {start: 3, end: 13, query: "character"});
    assert.deepEqual(slashRange("\ufffc/", 2), {start: 1, end: 2, query: ""});
    assert.deepEqual(slashRange("先规划\n/换人 后文", 7), {start: 4, end: 7, query: "换人"});
    assert.equal(slashRange("https://example.com", 19), null);
    assert.equal(slashRange("/tmp/file", 9), null);
    assert.equal(slashRange("文字/skill", 8), null);
    assert.equal(slashRange("/skill", 1, 6), null);
    assert.equal(slashRange("/skill", 0), null);
  }
  // choosing a skill from the middle of a slash token replaces the complete token
  {
    assert.deepEqual(slashRange("\ufffc /character 后文", 7), {start: 2, end: 12, query: "char"});
  }
  // a dismissed mention stays closed until the caret leaves and returns
  {
    const mention = 1;
    assert.equal(isCaretNavigationKey("ArrowRight"), true);
    assert.equal(isCaretNavigationKey("ArrowRight", true), false);
    assert.equal(isCaretNavigationKey("a"), false);

    const stayed = mentionDismissAfterEvent(mention, false, mention);
    assert.deepEqual(stayed, {
      dismissedStart: mention,
      leftSinceDismiss: false,
      open: false,
    });

    const left = mentionDismissAfterEvent(mention, false, null);
    assert.deepEqual(left, {
      dismissedStart: null,
      leftSinceDismiss: false,
      open: false,
    });
    const returned = mentionDismissAfterEvent(
      left.dismissedStart,
      left.leftSinceDismiss,
      mention,
    );
    assert.deepEqual(returned, {
      dismissedStart: null,
      leftSinceDismiss: false,
      open: true,
    });

    // Coalesced 2 → 3 → 2: the outside caret is never reported, but a
    // navigation key has already marked the leave.
    const coalesced = mentionDismissAfterEvent(mention, true, mention);
    assert.deepEqual(coalesced, {
      dismissedStart: null,
      leftSinceDismiss: false,
      open: true,
    });
  }
});

// Reference Fingerprint
test("Reference Fingerprint — createNode", () => {
  // layout and relation changes do not rescan unchanged embedded media
  {
    const node = createNode("image", undefined, {
      src: "data:image/png;base64," + "abcd".repeat(10000),
      title: "Original",
    });
    const original = String.prototype.charCodeAt;
    let reads = 0;
    String.prototype.charCodeAt = function (this: string, index: number) {
      reads++;
      return original.call(this, index);
    };
    try {
      const first = nodeReferenceAsset(node, "first relation");
      assert.ok(reads > 40000);
      const scanned = reads;
      for (let index = 0; index < 30; index++) {
        const moved = {
          ...node,
          position: { x: index, y: index * 2 },
          width: 200 + index,
        };
        const next = nodeReferenceAsset(moved, "another relation");
        assert.equal(next.fingerprint, first.fingerprint);
        assert.equal(next.referenceId, "another relation");
      }
      assert.equal(
        reads,
        scanned,
        "drag frames must not reread media characters",
      );
      node.data.title = "Renamed";
      assert.equal(nodeReferenceAsset(node).name, "Renamed");
      assert.equal(reads, scanned);
      const copy = nodeReferenceAsset({ ...node, id: "independent copy" });
      assert.notEqual(copy.fingerprint, first.fingerprint);
      assert.equal(
        reads,
        scanned,
        "equal data may share computation, not logical identity",
      );
      node.data.src += "AAAA";
      assert.notEqual(nodeReferenceAsset(node).fingerprint, first.fingerprint);
      assert.ok(
        reads > scanned,
        "real content changes must invalidate the digest",
      );
    } finally {
      String.prototype.charCodeAt = original;
    }
  }
  // text, availability and actual byte changes invalidate cached metadata
  {
    const node = createNode("text", undefined, { text: "first" });
    const first = nodeReferenceAsset(node);
    node.data.text = "second 文本";
    const second = nodeReferenceAsset(node);
    assert.notEqual(second.fingerprint, first.fingerprint);
    assert.equal(second.size, new TextEncoder().encode(node.data.text).length);
    node.data.byteSize = 100;
    assert.equal(nodeReferenceAsset(node).size, 100);
    node.data.assetState = "missing";
    assert.notEqual(nodeReferenceAsset(node).fingerprint, second.fingerprint);
    node.data.assetState = "ready";
    assert.equal(nodeReferenceAsset(node).fingerprint, second.fingerprint);
  }
  // subject main, auxiliary and voice mutations refresh the source fingerprint
  {
    const node = createNode("subject", undefined, {
      subject: {
        category: "character",
        description: "Description",
        main: { id: "main", kind: "image", title: "Main", src: "main image" },
        auxiliaries: [
          {
            id: "auxiliary",
            kind: "image",
            title: "Auxiliary",
            src: "auxiliary image",
          },
        ],
        voice: { id: "voice", kind: "audio", title: "Voice", src: "voice" },
      },
    });
    const subject = node.data.subject!;
    let before = nodeReferenceAsset(node).fingerprint;
    subject.description = "Changed description";
    assert.equal(nodeReferenceAsset(node).fingerprint, before);
    for (const resource of [
      subject.main!,
      subject.auxiliaries[0]!,
      subject.voice!,
    ]) {
      resource.src += " changed";
      const current = nodeReferenceAsset(node).fingerprint;
      assert.notEqual(current, before);
      before = current;
    }
    subject.auxiliaries = [];
    assert.notEqual(nodeReferenceAsset(node).fingerprint, before);
  }
  // reference eligibility does not serialize subject media
  {
    const node = createNode("subject", undefined, {
      subject: {
        category: "character",
        description: "",
        main: { id: "main", kind: "image", title: "Image", src: "media" },
        auxiliaries: [],
      },
    });
    const original = JSON.stringify;
    let calls = 0;
    JSON.stringify = ((
      value: unknown,
      replacer?: any,
      space?: string | number,
    ) => {
      calls++;
      return original(value, replacer, space);
    }) as typeof JSON.stringify;
    try {
      for (let index = 0; index < 50; index++)
        assert.equal(canSourceReference(node), true);
      assert.equal(calls, 0);
      assert.equal(referenceMaterial(node), '["media",null]');
      assert.equal(
        calls,
        1,
        "full material serialization is reserved for explicit content reads",
      );
      node.data.assetState = "missing";
      assert.equal(canSourceReference(node), false);
    } finally {
      JSON.stringify = original;
    }
  }
});

// Pending Canvas References
test("Pending Canvas References — createNode / pendingCanvasReferences", () => {
  // staging keeps blank nodes and media information without treating generation prompts as saved text
  {
    const video = createNode("video", undefined, {
      title: "镜头",
      src: "data:video/mp4,fixture",
    });
    const blank = createNode("image", undefined, { title: "空白节点" });
    const prompt = createNode("text", undefined, {
      prompt: "Not a saved output",
    });
    const missing = createNode("image", undefined, {
      src: "data:image/png,old",
      assetState: "missing",
    });
    const before = structuredClone([video, blank, prompt, missing]);
    const staged = pendingCanvasReferences([video, blank, prompt, missing]);
    assert.equal(staged.length, 4);
    assert.equal(staged[0]!.metadataOnly, true);
    assert.equal(staged[0]!.error, null);
    assert.match(staged[1]!.error!, /尚无已保存/);
    assert.match(staged[2]!.error!, /尚无已保存/);
    assert.match(staged[3]!.error!, /已丢失/);
    assert.throws(
      () => pendingReferenceInsertion("Keep the draft", 3, staged),
      /整批未插入/,
    );
    assert.deepEqual([video, blank, prompt, missing], before);
  }
  // batch insertion keeps existing text, respects the clicked caret and rejects an overlong batch atomically
  {
    const a = createNode("text", undefined, { title: "A", text: "Actual text" });
    const b = createNode("image", undefined, {
      title: "B",
      src: "data:image/png,fixture",
    });
    const items = pendingCanvasReferences([a, b]);
    const inserted = pendingReferenceInsertion("before after", 7, items);
    assert.equal(inserted.value, "before @A @B after");
    assert.equal(inserted.caret, 13);
    assert.equal(
      pendingReferenceInsertion("before after", 999, items).value,
      "before after @A @B ",
    );
    assert.throws(
      () => pendingReferenceInsertion("before after", 7, items, 15),
      /整批未插入/,
    );
    const many = Array.from({ length: 70 }, () => items[0]!);
    assert.equal(pendingReferenceInsertion("", 0, many).value, "@A ".repeat(70));
  }
  // same-named selected nodes retain separate identities; title and material changes invalidate preparation
  {
    const a = createNode("text", undefined, { title: "Same", text: "one" }),
      b = createNode("text", undefined, { title: "Same", text: "two" });
    const selected = pendingCanvasReferences([a, b, a]);
    assert.deepEqual(
      selected.map((item) => item.nodeId),
      [a.id, b.id],
    );
    assert.equal(samePendingReferences([selected[0]!], [selected[1]!]), false);
    assert.equal(
      samePendingReferences(
        selected.slice(0, 1),
        pendingCanvasReferences([
          { ...a, data: { ...a.data, text: "new body" } },
        ]),
      ),
      false,
    );
    assert.equal(
      samePendingReferences(
        selected.slice(0, 1),
        pendingCanvasReferences([
          { ...a, data: { ...a.data, title: "Renamed" } },
        ]),
      ),
      false,
    );
    assert.equal(
      samePendingReferences(
        selected.slice(0, 1),
        pendingCanvasReferences([{ ...a, position: { x: 100, y: 100 } }]),
      ),
      true,
    );
  }
  // subjects stage one node with its actual main image; description-only subjects cannot be inserted
  {
    const subject = createNode("subject", undefined, {
      title: "角色",
      subject: { description: "角色描述", category: "person", auxiliaries: [] },
    });
    assert.match(pendingCanvasReferences([subject])[0]!.error!, /尚无已保存/);
    subject.data.subject!.main = {
      id: "main",
      kind: "image",
      title: "肖像",
      src: "data:image/png,fixture",
    };
    const staged = pendingCanvasReferences([subject])[0]!;
    assert.equal(staged.error, null);
    assert.equal(staged.thumbnail, subject.data.subject!.main.src);
    assert.equal(pendingReferenceInsertion("", 0, [staged]).value, "@角色 ");
  }
  // a node already referenced by the composer is not staged a second time
  {
    const text = createNode("text", undefined, { title: "文本 1", text: "正文" });
    const image = createNode("image", undefined, {
      title: "图 1",
      src: "data:image/png,fixture",
    });
    const staged = pendingCanvasReferences([text, image]);
    assert.deepEqual(
      staged.map((item) => item.nodeId),
      [text.id, image.id],
    );
    const referenced = new Set([text.id, image.id!]);
    assert.deepEqual(unreferencedPendingItems(staged, referenced), []);
    assert.deepEqual(
      unreferencedPendingItems(staged, new Set([text.id])).map((item) => item.nodeId),
      [image.id],
    );
    assert.equal(staged.length, 2);
  }
});

test("programmatic first-run selection stays suppressed across publication and chat opening until explicitly selected", () => {
  const node = createNode("image", undefined, { title: "空白图片" });
  const suppression = { projectId: "project-1", nodeIds: [node.id] };
  assert.deepEqual(
    suppressProgrammaticPendingReferences(
      pendingCanvasReferences([]),
      "project-1",
      suppression,
    ),
    [],
  );
  assert.deepEqual(
    suppressProgrammaticPendingReferences(
      pendingCanvasReferences([node]),
      "project-1",
      suppression,
    ),
    [],
  );
  assert.match(
    suppressProgrammaticPendingReferences(
      pendingCanvasReferences([node]),
      "project-2",
      suppression,
    )[0]!.error!,
    /尚无已保存/,
  );
  const released = suppressProgrammaticPendingReferences(
    pendingCanvasReferences([node]),
    "project-1",
    null,
  );
  assert.match(released[0]!.error!, /尚无已保存/);
  const mixed = createNode("image", undefined, { title: "已有素材", src: "fixture" });
  assert.deepEqual(
    suppressProgrammaticPendingReferences(
      pendingCanvasReferences([node, mixed]),
      "project-1",
      suppression,
    ).map((item) => item.nodeId),
    [mixed.id],
  );
});

test("a mixed selection stays fresh while its referenced item is already in the draft", () => {
  const referencedNode = createNode("text", undefined, {
    title: "已有参考",
    text: "正文",
  });
  const freshNode = createNode("image", undefined, {
    title: "新增参考",
    src: "data:image/png,fixture",
  });
  const selected = [referencedNode, freshNode];
  const referenced = new Set([referencedNode.id]);
  const filtered = unreferencedPendingItems(
    pendingCanvasReferences(selected),
    referenced,
  );
  assert.deepEqual(filtered.map((item) => item.nodeId), [freshNode.id]);
  assert.equal(sameStagedPendingReferences(selected, referenced, filtered), true);
  assert.equal(
    sameStagedPendingReferences(
      selected,
      referenced,
      pendingCanvasReferences(selected),
    ),
    false,
  );
});

// Selection References
const image = () =>
  createNode("image", undefined, { src: "fixture", mediaRole: "asset" });

test("Selection References — multi-selection includes headings and parent offsets at every zoom", () => {
  // multi-selection includes headings and parent offsets at every zoom
  {
    const group = createNode("group", { x: 100, y: 50 });
    const a = image(),
      b = image();
    a.parentId = group.id;
    a.position = { x: 20, y: 30 };
    b.position = { x: 600, y: 300 };
    for (const zoom of [0.08, 0.6, 1, 4]) {
      const layout = multiSelectionGeometry([a, b], [group, a, b], zoom)!;
      assert.ok(layout.frame.x < 120);
      assert.ok(layout.frame.y < 80 - 28);
      assert.ok(layout.frame.x + layout.frame.width > b.position.x + b.width);
      assert.equal(Math.round((120 - layout.frame.x) * zoom), 6);
      assert.ok(
        Math.abs(
          (layout.port.x - layout.frame.x - layout.frame.width) * zoom - 16,
        ) < 1e-8,
      );
    }
    assert.equal(multiSelectionGeometry([a], [a], 1), null);
  }
  // selection magnet uses screen-space travel and releases outside the activation radius
  {
    const anchor = { x: 100, y: 200 };
    for (const zoom of [0.08, 0.6, 1, 4]) {
      const near = { x: anchor.x + 5 / zoom, y: anchor.y };
      assert.deepEqual(magneticSelectionPort(anchor, near, zoom), near);
      const capped = magneticSelectionPort(
        anchor,
        { x: anchor.x + 24 / zoom, y: anchor.y },
        zoom,
      );
      assert.ok(Math.abs((capped.x - anchor.x) * zoom - 12) < 1e-8);
      assert.deepEqual(
        magneticSelectionPort(
          anchor,
          { x: anchor.x + 50 / zoom, y: anchor.y },
          zoom,
        ),
        anchor,
      );
    }
  }
  // fan previews start at each material, including nested sources, and share the cursor endpoint
  {
    const group = createNode("group", { x: 100, y: 50 });
    const a = image(),
      b = image();
    a.parentId = group.id;
    a.position = { x: 20, y: 30 };
    b.position = { x: 120, y: 500 };
    const end = { x: 900, y: 350 };
    const paths = sourceReferencePreviews([group, a, b], [a.id, b.id], end);
    assert.deepEqual(
      paths.map((item) => item.sourceId),
      [a.id, b.id],
    );
    for (const [index, item] of paths.entries()) {
      const numbers = item.path.match(/-?\d*\.?\d+(?:e[-+]?\d+)?/gi)!.map(Number);
      const node = [a, b][index];
      assert.deepEqual(numbers.slice(0, 2), [
        120 + node.width,
        (index ? 500 : 80) + node.height / 2,
      ]);
      assert.deepEqual(numbers.slice(-2), [end.x, end.y]);
    }
  }
  // batch references preserve source identity and skip existing relations
  {
    const document = createDocument();
    const a = image(),
      b = image(),
      target = createNode("video");
    document.nodes = [a, b, target];
    const first = planReferenceBatch(document, [a.id, b.id, a.id], target.id);
    assert.equal(first.issue, null);
    assert.deepEqual(
      first.edges.map((edge) => edge.source),
      [a.id, b.id],
    );
    assert.equal(document.edges.length, 0);
    document.edges = [first.edges[0]];
    const repeated = planReferenceBatch(document, [a.id, b.id], target.id);
    assert.deepEqual(
      repeated.edges.map((edge) => edge.source),
      [b.id],
    );
  }
  // cumulative capacity failures reject the entire batch
  {
    const document = createDocument();
    const sources = [image(), image(), image()];
    const target = createNode("video", undefined, {
      settings: { videoMode: "first-last" },
    });
    document.nodes = [...sources, target];
    const plan = planReferenceBatch(
      document,
      sources.map((node) => node.id),
      target.id,
    );
    assert.equal(plan.issue?.code, "frame_capacity_exceeded");
    assert.deepEqual(plan.edges, []);
    assert.deepEqual(document.edges, []);
  }
});

test("mixed kinds, missing sources and locked nodes cannot partially connect", () => {
  const document = createDocument();
  const a = image(),
    b = createNode("audio", undefined, { src: "fixture" });
  const target = createNode("image");
  document.nodes = [a, b, target];
  assert.equal(
    planReferenceBatch(document, [a.id, b.id], target.id).issue?.code,
    "source_type_unsupported",
  );
  assert.equal(
    planReferenceBatch(document, [a.id, "missing"], target.id).issue?.code,
    "endpoint_missing",
  );
  a.locked = true;
  assert.equal(
    planReferenceBatch(document, [a.id, b.id], target.id).issue?.code,
    "locked",
  );
  a.locked = false;
  assert.equal(
    planReferenceBatch(document, [a.id, target.id], target.id).issue?.code,
    "self_connection",
  );
  assert.deepEqual(
    batchCreationKinds(document, [a.id, b.id], ["text", "image", "video"]),
    ["text", "video"],
  );
});

test("generation mentions rank connected identities first without changing other pickers", () => {
  const nodes = ["one", "two", "three"].map((src) =>
    createNode("image", undefined, { title: "same.png", mediaRole: "asset", src }),
  );
  const original = referenceCandidates(nodes, []);
  const linked = referenceCandidates(nodes, [], () => null, new Set([nodes[2]!.id]));
  assert.deepEqual(linked.map((item) => item.id), [2, 0, 1].map((index) => original[index]!.id));
  assert.equal(linked[0]!.connected, true);
  assert.equal(original[2]!.connected, undefined);
  assert.deepEqual(linked.slice(1), original.slice(0, 2));
});
