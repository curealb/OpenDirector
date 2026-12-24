import type { ReactNode, RefObject } from "react";

import { request as apiRequest, json as apiJson } from "../../../backend/api.ts";
import type { AssistantModelSelection } from "../../../backend/chat.ts";
import { creationClient } from "../../../backend/creationClient.ts";
import { imagePresetsFromFields } from "../../assistant/promptSkill.ts";
import type { CanvasNode, CanvasNodeKind } from "../../providers/model.ts";
import type { SettingsModelKind } from "../../providers/ModelServiceForm";
import type { ToolSetup } from "../../providers/ToolModelSetup";
import { CanvasIcon } from "../CanvasIcon";
import type { GenerationJob } from "../generationHistory.ts";
import { incomingReferenceNodes } from "../generationReferenceContent.ts";
import { NodeComposer } from "../NodeComposer";
import type { PromptOptimizationResult } from "../promptOptimization.ts";
import { TextNodeComposer } from "../TextNodeComposer";
import { TooltipButton } from "../TooltipButton";
import { videoDraftSize } from "../videoDraftSize";
import {
  pinnedPrecheckNodes,
  presetReferenceSources,
} from "../workspaceInteraction.ts";
import { supportsGenerationComposer } from "./composerKinds.ts";
import type { WorkspaceRuntime } from "./runtimeTypes.ts";

export interface ComposerSlotContext {
  node: CanvasNode;
  rt: WorkspaceRuntime;
  readOnly: boolean;
  expanded: boolean;
}

export type KindComposerRenderers = Partial<
  Record<CanvasNodeKind, (context: ComposerSlotContext) => ReactNode>
>;

export interface GenerationComposerDockProps {
  rt: WorkspaceRuntime;
  readOnly: boolean;
  currentDraft?: GenerationJob;
  assistantModel: RefObject<{
    projectId: string;
    selection: AssistantModelSelection | null;
  } | null>;
  optimizedPrompts: RefObject<Map<string, string>>;
  modelSetupFor: (
    requirement:
      | string
      | WorkspaceRuntime["toolCatalog"]["capabilities"][keyof WorkspaceRuntime["toolCatalog"]["capabilities"]]
      | undefined,
  ) => ToolSetup | undefined;
  onOpenModelSettings: (kind: SettingsModelKind | null) => void;
  onFinalizeDraft: (id: string, confirmed?: string) => Promise<void>;
  onSetFramePicker: (
    picker: ((source: CanvasNode) => void) | undefined,
  ) => void;
  extraComposerKinds?: ReadonlySet<CanvasNodeKind>;
  renderKindComposer?: KindComposerRenderers;
}

export function GenerationComposerDock({
  rt,
  readOnly,
  currentDraft,
  assistantModel,
  optimizedPrompts,
  modelSetupFor,
  onOpenModelSettings,
  onFinalizeDraft,
  onSetFramePicker,
  extraComposerKinds,
  renderKindComposer,
}: GenerationComposerDockProps) {
  const {
    backendCatalog,
    cancelServiceRuns,
    command,
    composerElement,
    composerExpanded,
    composerIncoming,
    composerNode,
    composerPromptFocusRequest,
    composerRunning,
    doc,
    generationReferenceControls,
    hasComposer,
    historyRef,
    interacting,
    notify,
    persist,
    prepareGeneration,
    referenceTarget,
    references,
    root,
    selectionPresentation,
    setComposerPromptFocusRequest,
    setDismissedComposer,
    setExpandedComposerId,
    setLibraryOpen,
    setPanel,
    spacePressed,
    submissionAssets,
    t,
    toolCatalog,
    toolRevision,
  } = rt;

  if (
    !hasComposer ||
    !composerNode ||
    !supportsGenerationComposer(composerNode.type, extraComposerKinds)
  ) {
    return null;
  }

  const customRenderer = renderKindComposer?.[composerNode.type];
  const hiddenWhileInteracting =
    !composerExpanded &&
    (interacting ||
      references.connecting ||
      spacePressed ||
      !selectionPresentation.visible);

  return (
    <>
      {composerExpanded && (
        <div
          className="cw-composer-backdrop"
          aria-hidden="true"
          onPointerDown={(event) => {
            event.preventDefault();
            event.stopPropagation();
          }}
          onClick={(event) => {
            event.stopPropagation();
            setExpandedComposerId(null);
          }}
        />
      )}
      <div
        ref={composerElement}
        className="cw-composer-dock"
        data-node-kind={composerNode.type}
        data-preview-controls={readOnly}
        data-expandable="true"
        data-expanded={composerExpanded}
        role={composerExpanded ? "dialog" : undefined}
        aria-modal={composerExpanded ? true : undefined}
        aria-label={
          composerExpanded
            ? t("canvas.workspace.aria.expandedComposer")
            : undefined
        }
        style={
          composerExpanded
            ? undefined
            : {
                ...selectionPresentation.placement?.composer,
                width: selectionPresentation.composerWidth,
                maxHeight: selectionPresentation.composerMaxHeight,
                transform: selectionPresentation.composerTransform,
              }
        }
        data-interacting={hiddenWhileInteracting}
        aria-hidden={hiddenWhileInteracting}
        inert={readOnly || hiddenWhileInteracting}
        onKeyDownCapture={(event) => {
          if (!composerExpanded || event.nativeEvent.isComposing) return;
          if (event.key === "Escape") {
            event.preventDefault();
            event.stopPropagation();
            setExpandedComposerId(null);
            composerElement.current
              ?.querySelector<HTMLButtonElement>(".cw-composer-expand")
              ?.focus({ preventScroll: true });
          } else if (event.key === "Tab") {
            const controls = [
              ...event.currentTarget.querySelectorAll<HTMLElement>(
                'button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),[contenteditable="true"],[tabindex="0"]',
              ),
            ].filter(
              (element) =>
                element.getClientRects().length &&
                !element.closest("[hidden],[inert]"),
            );
            const edge = event.shiftKey ? controls[0] : controls.at(-1);
            if (document.activeElement === edge) {
              event.preventDefault();
              (event.shiftKey ? controls.at(-1) : controls[0])?.focus();
            }
          }
        }}
      >
        <div className="cw-composer-window-controls">
          <TooltipButton
            type="button"
            className="cw-composer-expand"
            disabled={composerRunning}
            label={
              composerExpanded
                ? t("canvas.workspace.composer.collapse")
                : t("canvas.workspace.composer.expand")
            }
            aria-label={
              composerExpanded
                ? t("canvas.workspace.composer.collapse")
                : t("canvas.workspace.composer.expand")
            }
            aria-expanded={composerExpanded}
            onPointerDown={(event) => event.preventDefault()}
            onClick={() =>
              setExpandedComposerId(composerExpanded ? null : composerNode.id)
            }
          >
            <CanvasIcon
              name={composerExpanded ? "collapse" : "expand"}
              size={14}
            />
          </TooltipButton>
          <TooltipButton
            className="cw-composer-dismiss"
            disabled={composerRunning}
            label={t("canvas.workspace.composer.close")}
            onClick={() => {
              setExpandedComposerId(null);
              setDismissedComposer(composerNode.id);
              root.current?.focus({ preventScroll: true });
            }}
          >
            <CanvasIcon name="close" size={14} />
          </TooltipButton>
        </div>
        {customRenderer ? (
          customRenderer({
            node: composerNode,
            rt,
            readOnly,
            expanded: composerExpanded,
          })
        ) : composerNode.type === "text" ? (
          <TextNodeComposer
            key={`${composerNode.id}:${toolRevision}`}
            node={composerNode}
            incoming={composerIncoming}
            referenceControls={generationReferenceControls(composerNode)}
            models={backendCatalog.generationModels}
            onCheckModels={backendCatalog.refreshAvailability}
            onUpdate={(patch) =>
              command({
                type: "update-node",
                id: composerNode.id,
                patch: { data: patch },
              })
            }
            onRun={() => prepareGeneration(composerNode.id)}
            onCancel={() => cancelServiceRuns(composerNode.id)}
            onPickReference={() => {
              setExpandedComposerId(null);
              referenceTarget.current = composerNode.id;
              setLibraryOpen(true);
            }}
            running={composerRunning}
          />
        ) : (
          <NodeComposer
            key={`${composerNode.id}:${toolRevision}`}
            selectedNode={composerNode}
            projectId={doc.id}
            focusRequest={composerPromptFocusRequest}
            promptFocusBlocked={readOnly || hiddenWhileInteracting}
            onFocusRequestHandled={(request) =>
              setComposerPromptFocusRequest((current) =>
                current &&
                current.projectId === request.projectId &&
                current.nodeId === request.nodeId &&
                current.token === request.token
                  ? null
                  : current,
              )
            }
            previewSpace={
              composerExpanded ? undefined : selectionPresentation.previewSpace
            }
            incomingNodes={composerIncoming}
            imagePresets={imagePresetsFromFields(
              toolCatalog.capabilities["image-presets"]?.fields,
            )}
            pinnedPrecheck={pinnedPrecheckNodes({
              node: composerNode,
              incoming: composerIncoming,
              assets:
                typeof submissionAssets === "function"
                  ? submissionAssets()
                  : [],
            })}
            presetSources={
              composerNode.type === "image" &&
              (composerNode.data.settings?.imagePreset ?? "none") !== "none"
                ? presetReferenceSources({
                    node: composerNode,
                    incoming: incomingReferenceNodes(doc, composerNode.id, true),
                    assets:
                      typeof submissionAssets === "function"
                        ? submissionAssets()
                        : [],
                  })
                : undefined
            }
            referenceControls={generationReferenceControls(composerNode)}
            onUpdate={(patch, previewRatio) =>
              command({
                type: "update-node",
                id: composerNode.id,
                patch: {
                  data: patch,
                  ...(previewRatio &&
                    videoDraftSize(
                      composerNode,
                      previewRatio,
                      creationClient(doc.id).snapshot,
                    )),
                },
              })
            }
            currentDraft={currentDraft}
            onFinalizeDraft={
              backendCatalog.connected && !readOnly
                ? onFinalizeDraft
                : undefined
            }
            onDraftHistory={() => setPanel("history")}
            onRun={() => prepareGeneration(composerNode.id)}
            onCancel={() => {
              cancelServiceRuns(composerNode.id);
            }}
            onPickReference={(field) => {
              setExpandedComposerId(null);
              const { onFrame } = generationReferenceControls(composerNode);
              onSetFramePicker(
                () => (source: CanvasNode) => onFrame(source, field),
              );
              setLibraryOpen(true);
            }}
            running={composerRunning}
            lastOptimizedText={optimizedPrompts.current.get(
              `${doc.id}:${composerNode.id}`,
            )}
            onPromptOptimized={(text) => {
              optimizedPrompts.current.set(`${doc.id}:${composerNode.id}`, text);
              notify(
                t("generation.optimize.toast", {
                  shortcut: navigator.platform.includes("Mac")
                    ? "⌘ + Z"
                    : "Ctrl+Z",
                }),
              );
            }}
            onOptimizationNotice={(message, error) => notify(message, { error })}
            onOptimizePrompt={async (data, signal) => {
              const current = historyRef.current.present;
              const active = assistantModel.current;
              if (active?.projectId !== current.id || !active.selection)
                throw new Error(t("generation.optimize.agentLoading"));
              if (!(await persist(current, false)))
                throw new Error(t("generation.optimize.saveFailed"));
              signal.throwIfAborted();
              return apiRequest<PromptOptimizationResult>(
                `/creation/projects/${current.id}/items/${composerNode.id}/optimize-prompt`,
                {
                  ...apiJson("POST", {
                    ...data,
                    preferredModelId: rt.assistantModels.agent ?? null,
                    assistantModel: active.selection,
                  }),
                  signal,
                },
              );
            }}
            backendModels={backendCatalog.generationModels}
            onCheckModels={backendCatalog.refreshAvailability}
            removeWatermark={backendCatalog.settings?.removeWatermark}
            modelSetupFor={modelSetupFor}
            onConfigureModel={onOpenModelSettings}
          />
        )}
      </div>
    </>
  );
}
