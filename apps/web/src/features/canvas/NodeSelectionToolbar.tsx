import {
  Fragment,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
} from "react";
import { CanvasIcon } from "./CanvasIcon";
import { ToolIcon } from "../media-tools/ToolIcon";
import type { ToolGlyphName } from "../media-tools/toolGlyphs";
import { TooltipButton } from "./TooltipButton";
import { GridSplitOptions, SelectionToolbarMenu } from "./SelectionToolbarMenu";
import type { CanvasNode } from "../providers/model";
import type { GroupLayout } from "./operations";
import type { CanvasToolId } from "../media-tools/toolCatalog";
import { useT } from "../../i18n/I18nProvider";
import type { MessageKey } from "../../i18n/messages";
import "./node-selection-toolbar.css";

export type SelectionEditorMode =
  | "default"
  | "trim"
  | "frame"
  | "extract-audio";

export interface NodeSelectionToolbarProps {
  node: CanvasNode;
  locked?: boolean;
  /** The caller owns positioning in screen space, outside the zoomed viewport. */
  style?: CSSProperties;
  className?: string;
  /** Opens this operation's dedicated source-bound editing session. */
  onTool?: (tool: CanvasToolId) => void;
  maskAction?: "apply" | "original" | "mask-only";
  videoToolStatus?: (tool: CanvasToolId) => { setup: true } | { reason: string } | undefined;
  presets?: readonly { value: string | number; label: string }[];
  onPreset?: (preset: string) => void;
  onEdit?: (mode: SelectionEditorMode) => void;
  onOutput?: () => void;
  outputBusy?: boolean;
  onCaptureFrame?: (position: "first" | "last") => void;
  onGridSplit?: (rows: number, columns: number) => void;
  onPreview?: () => void;
  onDownload?: () => void;
  onAssistant?: () => void;
  /** Opens the text node in the large editing window; the trailing control in the bar. */
  onExpand?: () => void;
  onRename?: () => void;
  onDuplicate?: () => void;
  onDelete?: () => void;
  /** Group actions: run the members' pipeline, ungroup, arrange, recolor. */
  onRunWorkflow?: () => void;
  workflowRunning?: boolean;
  pipelinePaused?: boolean;
  onPauseWorkflow?: () => void;
  onForceRerunPipeline?: () => void;
  onCancelPipeline?: () => void;
  onRetryPipeline?: () => void;
  onOpenPipelineDrawer?: () => void;
  pipelineBusy?: boolean;
  onViewGroupPlan?: () => void;
  onUngroup?: () => void;
  onLayout?: (layout: GroupLayout) => void;
  onGroupColor?: (color: string) => void;
}

/** Group background presets; "" restores the default style. */
export const GROUP_COLORS: readonly [string, MessageKey][] = [
  ["", "canvas.selection.group.colorDefault"],
  ["#8b8f9a", "canvas.selection.group.colorGray"],
  ["#e5484d", "canvas.selection.group.colorRed"],
  ["#f76b15", "canvas.selection.group.colorOrange"],
  ["#ffc53d", "canvas.selection.group.colorYellow"],
  ["#30a46c", "canvas.selection.group.colorGreen"],
  ["#3e63dd", "canvas.selection.group.colorBlue"],
  ["#8e4ec6", "canvas.selection.group.colorPurple"],
];

type Action = {
  id: string;
  label: string;
  icon: string;
  /** Solid tool glyph; tool actions outweigh the line icons used for chrome. */
  glyph?: ToolGlyphName;
  run?: () => void;
  options?: MenuOption[];
  disabled?: boolean;
  iconOnly?: boolean;
  destructive?: boolean;
};
type MenuOption = {
  id: string;
  label: string;
  icon: string;
  description?: string;
  setup?: boolean;
  section?: string;
  run?: () => void;
  grid?: boolean;
  disabled?: boolean;
  /** Color swatch shown instead of the icon; "" draws the default swatch. */
  swatch?: string;
  /** Marks the current choice, such as the active background color. */
  checked?: boolean;
};
type OpenMenu = {
  nodeId: string;
  actionId: string;
  anchor: HTMLButtonElement;
  initialFocus: "first" | "last";
  grid?: boolean;
  /** Opened by pointing at the label, so the menu must not take focus. */
  hover?: boolean;
};

const imageTools: readonly [CanvasToolId, MessageKey, string, ToolGlyphName][] =
  [
    ["smart-edit", "canvas.selection.tool.smartEdit", "sparkle", "smart-edit"],
    ["panorama", "canvas.selection.tool.panorama", "expand", "panorama"],
    ["outpaint", "canvas.selection.tool.outpaint", "expand", "outpaint"],
    ["image-hd", "canvas.selection.tool.upscale", "image", "image-hd"],
    ["cutout", "canvas.selection.tool.cutout", "subject", "cutout"],
  ];
const editLabels: Partial<Record<CanvasNode["type"], MessageKey>> = {
  text: "canvas.selection.edit.text",
  timeline: "canvas.selection.edit.timeline",
  stack: "canvas.selection.edit.stack",
  tool: "canvas.selection.edit.tool",
  external: "canvas.selection.edit.external",
};

/** Selection actions stay distinct from generation controls. Empty media has no post-edit toolbar.
 * Local editors and tool drafts keep their own capability constraints.
 */
export function NodeSelectionToolbar({
  node,
  locked = false,
  style,
  className = "",
  onTool,
  videoToolStatus,
  maskAction,
  presets = [],
  onPreset,
  onEdit,
  onOutput,
  outputBusy = false,
  onCaptureFrame,
  onGridSplit,
  onPreview,
  onDownload,
  onAssistant,
  onExpand,
  onRename,
  onDuplicate,
  onDelete,
  onRunWorkflow,
  workflowRunning = false,
  pipelinePaused = false,
  onPauseWorkflow,
  onForceRerunPipeline,
  onCancelPipeline,
  onRetryPipeline,
  onOpenPipelineDrawer,
  pipelineBusy = false,
  onViewGroupPlan,
  onUngroup,
  onLayout,
  onGroupColor,
}: NodeSelectionToolbarProps) {
  const t = useT();
  const toolbar = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const [openMenu, setOpenMenu] = useState<OpenMenu | null>(null);
  const hasMedia = Boolean(node.data.src) && node.data.assetState !== "missing";
  useEffect(() => setOpenMenu(null), [node.id, node.type, locked, hasMedia]);
  // Pointing at a labelled action opens its menu; moving away closes it. The
  // delay keeps a pointer passing over the bar from opening every menu, and the
  // menu itself cancels the close so a diagonal move still reaches it.
  const openTimer = useRef<number | null>(null);
  const closeTimer = useRef<number | null>(null);
  const cancelOpen = () => {
    if (openTimer.current !== null) {
      window.clearTimeout(openTimer.current);
      openTimer.current = null;
    }
  };
  const cancelClose = () => {
    if (closeTimer.current !== null) {
      window.clearTimeout(closeTimer.current);
      closeTimer.current = null;
    }
  };
  useEffect(() => () => {
    cancelOpen();
    cancelClose();
  }, []);
  const mediaKind = ["image", "video", "audio", "file"].includes(node.type);
  const hasNodeActions = !mediaKind || hasMedia;
  const video = node.type === "video" && hasMedia;
  const maxWidth = style?.maxWidth;
  const compactVideo = video && typeof maxWidth === "number" && maxWidth < 460;
  const [layout, setLayout] = useState<{
    width: CSSProperties["maxWidth"];
    translate: typeof t;
    maskAction?: typeof maskAction;
    visible: number;
  }>();
  const measuring = video && (!layout || layout.maskAction !== maskAction || layout.width !== maxWidth || layout.translate !== t);
  useLayoutEffect(() => {
    const bar = toolbar.current;
    if (!measuring || !bar) return;
    const menus = [...bar.querySelectorAll<HTMLButtonElement>('button[aria-haspopup="menu"]')];
    const more = menus.pop();
    if (!more) return;
    const gap = parseFloat(getComputedStyle(more.parentElement!).columnGap);
    let excess = bar.scrollWidth - bar.clientWidth;
    if (excess > more.getBoundingClientRect().width + gap) {
      while (excess > 0 && menus.length)
        excess -= menus.pop()!.getBoundingClientRect().width + gap;
    }
    setLayout({ width: maxWidth, translate: t, maskAction, visible: menus.length });
  }, [measuring, maxWidth, t, maskAction]);
  if (!hasNodeActions) return null;

  const editing: Action[] = [];
  if (node.type === "timeline" && onOutput) {
    editing.push({ id: "output", label: t("timeline.output.title"), icon: "arrowUp", run: onOutput, disabled: locked || outputBusy });
  }
  const toolOption = (
    tool: CanvasToolId,
    label: string,
    icon: string,
    description?: string,
  ): MenuOption => ({
    id: tool,
    label,
    icon,
    description,
    run: () => onTool?.(tool),
    disabled: !onTool,
  });
  const addMenu = (
    id: string,
    label: string,
    icon: string,
    options: MenuOption[],
    glyph?: ToolGlyphName,
  ) => {
    if (options.some((option) => !option.disabled))
      editing.push({ id, label, icon, glyph, options, disabled: locked });
  };
  const addTool = (
    tool: CanvasToolId,
    label: string,
    icon: string,
    glyph?: ToolGlyphName,
  ) => {
    if (onTool)
      editing.push({
        id: tool,
        label,
        icon,
        glyph,
        iconOnly: compactVideo && tool === "audio-transcribe",
        run: () => onTool(tool),
        disabled: locked,
      });
  };
  const addEditor = (
    id: string,
    label: string,
    icon: string,
    mode: SelectionEditorMode,
  ) => {
    if (onEdit)
      editing.push({
        id,
        label,
        icon,
        run: () => onEdit(mode),
        disabled: locked,
      });
  };
  if (node.type === "group") {
    if (onRunWorkflow) {
      const label: MessageKey = workflowRunning
        ? "canvas.selection.group.running"
        : pipelinePaused
          ? "canvas.pipeline.action.resume"
          : "canvas.pipeline.action.run";
      editing.push({
        id: "run-workflow",
        label: t(label),
        icon: "play",
        run: onRunWorkflow,
        disabled: Boolean(workflowRunning || pipelineBusy || locked),
      });
    }
    if (onPauseWorkflow && !pipelinePaused)
      editing.push({
        id: "pause-workflow",
        label: t("canvas.pipeline.action.pause"),
        icon: "pause",
        run: onPauseWorkflow,
        disabled: Boolean(pipelineBusy),
      });
    if (onCancelPipeline)
      editing.push({
        id: "cancel-pipeline",
        label: t("canvas.pipeline.action.cancel"),
        icon: "close",
        run: onCancelPipeline,
        disabled: Boolean(pipelineBusy),
        destructive: true,
      });
    if (onRetryPipeline)
      editing.push({
        id: "retry-pipeline",
        label: t("canvas.pipeline.action.retryFailed"),
        icon: "rotate",
        run: onRetryPipeline,
        disabled: Boolean(pipelineBusy || locked),
      });
    if (onForceRerunPipeline)
      editing.push({
        id: "force-rerun-pipeline",
        label: t("canvas.pipeline.action.forceAll"),
        icon: "rotate",
        run: onForceRerunPipeline,
        disabled: Boolean(workflowRunning || pipelineBusy || locked),
      });
    if (onOpenPipelineDrawer)
      editing.push({
        id: "pipeline-drawer",
        label: t("canvas.pipeline.action.details"),
        icon: "history",
        run: onOpenPipelineDrawer,
      });
    if (onViewGroupPlan)
      editing.push({ id: "view-group-plan", label: t("canvas.selection.group.viewPlan"), icon: "text", run: onViewGroupPlan });
    if (onUngroup)
      editing.push({ id: "ungroup", label: t("canvas.selection.group.ungroup"), icon: "group", run: onUngroup, disabled: locked });
    if (onLayout)
      addMenu("layout", t("canvas.selection.group.layout"), "grid", [
        { id: "grid", label: t("canvas.selection.group.layoutGrid"), icon: "grid", run: () => onLayout("grid") },
        { id: "row", label: t("canvas.selection.group.layoutRow"), icon: "referenceArrowsHorizontal", run: () => onLayout("row") },
        { id: "column", label: t("canvas.selection.group.layoutColumn"), icon: "referenceArrowsVertical", run: () => onLayout("column") },
      ]);
    if (onGroupColor)
      addMenu(
        "group-color",
        t("canvas.selection.group.color"),
        "palette",
        GROUP_COLORS.map(([color, label]) => ({
          id: `color-${color || "default"}`,
          label: t(label),
          icon: "palette",
          swatch: color,
          checked: (node.color ?? "") === color,
          run: () => onGroupColor(color),
        })),
      );
  } else if (node.type === "image") {
    for (const [tool, labelKey, icon, glyph] of imageTools)
      addTool(tool, t(labelKey), icon, glyph);
    addMenu(
      "image-presets",
      t("canvas.selection.presets"),
      "sparkle",
      presets.map(({ value, label }) => ({
        id: String(value),
        label,
        icon:
          value === "multi-camera"
            ? "camera"
            : value === "storyboard"
              ? "grid"
              : value === "face-three-view"
                ? "face"
                : value === "product-three-view"
                  ? "product"
                  : "subject",
        run: () => onPreset?.(String(value)),
        disabled: !onPreset,
      })),
      "presets",
    );
    addTool(
      "view-control",
      t("canvas.selection.multiAngle"),
      "rotate",
      "view-control",
    );
    addTool("lighting", t("canvas.selection.lighting"), "palette", "lighting");
    addMenu(
      "marketing",
      t("canvas.selection.marketing"),
      "palette",
      [
        toolOption("multi-size", t("canvas.selection.multiSize"), "expand"),
        toolOption(
          "layer-decompose",
          t("canvas.selection.layerDecompose"),
          "stack",
        ),
        toolOption(
          "product-replacement",
          t("canvas.selection.productReplacement"),
          "image",
        ),
        toolOption(
          "dynamic-poster",
          t("canvas.selection.dynamicPoster"),
          "video",
        ),
      ],
      "marketing",
    );
    addMenu(
      "tools",
      t("canvas.selection.tools"),
      "tool",
      [
        toolOption(
          "inpainting-remove",
          t("canvas.selection.inpaintRemove"),
          "edit",
        ),
        toolOption("composition", t("canvas.selection.cropCompose"), "crop"),
        {
          id: "grid-split",
          label: t("canvas.selection.gridSplit"),
          icon: "grid",
          grid: true,
          disabled: !onGridSplit,
        },
        toolOption("annotation", t("canvas.selection.annotate"), "pencil"),
      ],
      "tools",
    );
  } else if (video) {
    const videoTool = (id: CanvasToolId, label: MessageKey, icon: string): MenuOption => {
      const status = videoToolStatus?.(id);
      return {
        ...toolOption(id, t(label), icon),
        setup: status && "setup" in status,
        description: status && "reason" in status ? status.reason : undefined,
      };
    };
    addMenu("video-cut", t("canvas.selection.video.cut"), "trim", [
      {
        id: "video-trim",
        label: t("canvas.selection.trimVideo"),
        icon: "trim",
        run: () => onEdit?.("trim"),
        disabled: !onEdit,
      },
      videoTool("video-crop", "canvas.selection.videoCrop", "crop"),
      {
        id: "capture-first",
        label: t("canvas.selection.firstFrame"),
        icon: "image",
        run: () => onCaptureFrame?.("first"),
        disabled: !onCaptureFrame,
      },
      {
        id: "capture-last",
        label: t("canvas.selection.lastFrame"),
        icon: "image",
        run: () => onCaptureFrame?.("last"),
        disabled: !onCaptureFrame,
      },
      {
        id: "capture-custom",
        label: t("canvas.selection.customFrame"),
        icon: "camera",
        run: () => onEdit?.("frame"),
        disabled: !onEdit,
      },
    ]);
    addMenu("video-quality", t("canvas.selection.video.quality"), "sliders", [
      videoTool("video-upscale", "canvas.selection.tool.upscale", "video"),
      videoTool("video-frame-interpolation", "canvas.selection.frameInterpolation", "video"),
      videoTool("video-compress", "tools.compression.title", "video"),
    ]);
    addMenu("video-rewrite", t("canvas.selection.video.rewrite"), "edit", [
      videoTool("video-extend", "canvas.selection.tool.videoExtend", "clock"),
      videoTool("video-partial-reshoot", "canvas.selection.tool.videoReshoot", "camera"),
      videoTool("video-edit", "canvas.selection.tool.videoEdit", "edit"),
      videoTool("video-subtitle-erasure", "canvas.selection.subtitleErase", "text"),
    ]);
    const subjects: MenuOption[] = [];
    if (maskAction !== "original" && maskAction !== "mask-only") {
      subjects.push(videoTool("video-matting", "canvas.selection.videoMatting", "subject"));
    }
    if (maskAction === "apply" || maskAction === "original") {
      subjects.push(videoTool("video-mask-composite", maskAction === "original"
        ? "canvas.selection.applyOriginal" : "canvas.selection.maskComposite", "stack"));
    }
    if (maskAction !== "original" && maskAction !== "mask-only") {
      subjects.push(
        videoTool("video-depth-capture", "canvas.selection.depthCapture", "subject"),
        videoTool("video-structure-reference", "canvas.selection.structureReference", "subject"),
        videoTool("video-blockout", "canvas.selection.videoBlockout", "subject"),
      );
    }
    addMenu("video-structure", t("canvas.selection.video.structure"), "subject", subjects);
    addMenu("video-sound", t("canvas.selection.video.sound"), "audio", [
      {
        id: "extract-audio",
        label: t("canvas.selection.extractAudio"),
        icon: "audio",
        description: t("canvas.selection.extractAudioHint"),
        run: () => onEdit?.("extract-audio"),
        disabled: !onEdit,
      },
      toolOption(
        "audio-separation",
        t("canvas.selection.separateTrack"),
        "sliders",
        t("canvas.selection.separateTrackHint"),
      ),
    ]);
    if (measuring || (layout && layout.visible < editing.length)) {
      const folded = measuring ? [] : editing.splice(layout!.visible);
      editing.push({
        id: "video-more",
        label: t("common.more"),
        icon: "more",
        disabled: locked,
        options: folded.flatMap(({ label, options }) =>
          (options ?? []).map((option, index) =>
            index ? option : { ...option, section: label },
          ),
        ),
      });
    }
  } else if (node.type === "audio") {
    addEditor("audio-trim", t("canvas.selection.trimAudio"), "trim", "trim");
    addTool("audio-separation", t("canvas.selection.separateTrack"), "audio");
  } else if (editLabels[node.type]) {
    addEditor("edit", t(editLabels[node.type]!), node.type, "default");
  }
  if (hasMedia && (node.type === "audio" || node.type === "video"))
    addTool("audio-transcribe", t("localModels.transcribeTitle"), "text");
  if (onAssistant && node.type !== "group" && hasNodeActions)
    editing.push({
      id: "assistant",
      label: t("canvas.selection.assistant"),
      icon: "sparkle",
      glyph: "assistant",
      iconOnly: compactVideo,
      run: onAssistant,
    });

  const outputs: Action[] = [];
  if (onPreview && hasMedia)
    outputs.push({
      id: "preview",
      label:
        node.type === "file"
          ? t("canvas.selection.previewFile")
          : t("canvas.selection.previewFullscreen"),
      icon: "fullscreen",
      run: onPreview,
      iconOnly: true,
    });
  if (onDownload && (hasMedia || node.type === "text" || node.type === "group"))
    outputs.push({
      id: "download",
      label: node.type === "group" ? t("canvas.selection.group.download") : t("common.download"),
      icon: "download",
      run: onDownload,
      iconOnly: true,
    });

  const organization: Action[] = [];
  // A group's bar holds only its own actions; rename and delete stay in the context menu.
  if (onRename && node.type !== "group" && hasNodeActions)
    organization.push({
      id: "rename",
      label: t("common.rename"),
      icon: "pencil",
      run: onRename,
      iconOnly: true,
      disabled: locked,
    });
  if (onDuplicate && node.type !== "group" && hasNodeActions)
    organization.push({
      id: "duplicate",
      label: t("canvas.selection.duplicate"),
      icon: "duplicate",
      run: onDuplicate,
      iconOnly: true,
    });
  if (onDelete && node.type !== "group" && hasNodeActions)
    organization.push({
      id: "delete",
      label: t("canvas.selection.deleteNode"),
      icon: "trash",
      run: onDelete,
      iconOnly: true,
      destructive: true,
      disabled: locked,
    });
  const groups = [editing, outputs, organization].filter(
    (group) => group.length,
  );
  if (!groups.length) return null;
  const menuAction =
    openMenu?.nodeId === node.id && !locked
      ? editing.find(
          (action) => action.id === openMenu.actionId && action.options,
        )
      : undefined;
  const showMenu = (
    action: Action,
    anchor: HTMLButtonElement,
    initialFocus: "first" | "last" = "first",
    hover = false,
  ) => {
    if (action.disabled) return;
    setOpenMenu({
      nodeId: node.id,
      actionId: action.id,
      anchor,
      initialFocus,
      hover,
    });
  };

  const navigate = (event: KeyboardEvent<HTMLDivElement>) => {
    // Canvas shortcuts must not delete or move nodes while operating a toolbar button.
    event.stopPropagation();
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    const buttons = [
      ...(toolbar.current?.querySelectorAll<HTMLButtonElement>(
        "button:not(:disabled)",
      ) ?? []),
    ];
    if (!buttons.length) return;
    event.preventDefault();
    const current = buttons.indexOf(
      document.activeElement as HTMLButtonElement,
    );
    const next =
      event.key === "Home"
        ? 0
        : event.key === "End"
          ? buttons.length - 1
          : (current + (event.key === "ArrowLeft" ? -1 : 1) + buttons.length) %
            buttons.length;
    buttons[next]?.focus({ preventScroll: true });
    buttons[next]?.scrollIntoView({ block: "nearest", inline: "nearest" });
  };
  return (
    <>
      <div
        ref={toolbar}
        role="toolbar"
        aria-label={t("canvas.selection.toolbar")}
        aria-orientation="horizontal"
        data-node-id={node.id}
        data-node-kind={node.type}
        className={`cw-selection-toolbar nodrag nopan nowheel ${className}`}
        style={style}
        onPointerDown={(event) => event.stopPropagation()}
        onClick={(event) => event.stopPropagation()}
        onDoubleClick={(event) => event.stopPropagation()}
        onWheel={(event) => event.stopPropagation()}
        onKeyDown={navigate}
      >
        {groups.map((actions, index) => (
          <div className="cw-selection-toolbar-group" key={actions[0]!.id}>
            {index > 0 && (
              <span
                className="cw-selection-toolbar-separator"
                aria-hidden="true"
              />
            )}
            {actions.map((action) => (
              <TooltipButton
                key={action.id}
                data-action={action.id}
                aria-label={action.label}
                aria-haspopup={
                  action.options
                    ? menuAction?.id === action.id && openMenu?.grid
                      ? "dialog"
                      : "menu"
                    : undefined
                }
                aria-expanded={
                  action.options ? menuAction?.id === action.id : undefined
                }
                aria-controls={
                  menuAction?.id === action.id ? menuId : undefined
                }
                shortcut={action.id === "output" ? (navigator.platform.includes("Mac") ? "⌘ Enter" : "Ctrl Enter") : undefined}
                label={
                  action.disabled && locked
                    ? t("canvas.selection.locked", { label: action.label })
                    : action.label
                }
                tooltipSide="top"
                // Labelled buttons already show their text; only icons and lock reasons need a tooltip.
                showTooltip={Boolean(action.iconOnly || (action.disabled && locked))}
                className={`${action.iconOnly ? "is-icon-only" : ""}${action.destructive ? " is-destructive" : ""}`}
                disabled={action.disabled}
                onClick={(event) => {
                  cancelOpen();
                  cancelClose();
                  if (action.options) {
                    if (menuAction?.id === action.id && !openMenu?.hover)
                      setOpenMenu(null);
                    else showMenu(action, event.currentTarget);
                  } else {
                    setOpenMenu(null);
                    action.run?.();
                  }
                }}
                onMouseEnter={(event) => {
                  if (!action.options || action.disabled || locked) return;
                  cancelClose();
                  cancelOpen();
                  const anchor = event.currentTarget;
                  if (openMenu?.actionId === action.id) return;
                  openTimer.current = window.setTimeout(() => {
                    openTimer.current = null;
                    showMenu(action, anchor, "first", true);
                  }, 120);
                }}
                onMouseLeave={() => {
                  cancelOpen();
                  if (openMenu?.hover && openMenu.actionId === action.id) {
                    cancelClose();
                    closeTimer.current = window.setTimeout(() => {
                      closeTimer.current = null;
                      setOpenMenu(null);
                    }, 180);
                  }
                }}
                onFocus={() => cancelOpen()}
                onKeyDown={(event) => {
                  if (
                    !action.options ||
                    !["ArrowDown", "ArrowUp"].includes(event.key)
                  )
                    return;
                  event.preventDefault();
                  event.stopPropagation();
                  cancelOpen();
                  showMenu(
                    action,
                    event.currentTarget,
                    event.key === "ArrowUp" ? "last" : "first",
                  );
                }}
              >
                {action.glyph ? (
                  <ToolIcon name={action.glyph} size={18} />
                ) : (
                  <CanvasIcon name={action.icon} size={16} />
                )}
                {!action.iconOnly && <span>{action.label}</span>}
                {action.options && <CanvasIcon name="chevronDown" size={12} />}
              </TooltipButton>
            ))}
          </div>
        ))}
        {onExpand && node.type === "text" && (
          <div className="cw-selection-toolbar-group cw-selection-toolbar-expand">
            <span
              className="cw-selection-toolbar-separator"
              aria-hidden="true"
            />
            <TooltipButton
              data-action="expand"
              className="is-icon-only"
              aria-label={t("canvas.selection.expandText")}
              aria-haspopup="dialog"
              label={t("canvas.selection.expandText")}
              tooltipSide="top"
              onClick={() => {
                setOpenMenu(null);
                onExpand();
              }}
            >
              <CanvasIcon name="expand" size={16} />
            </TooltipButton>
          </div>
        )}
      </div>
      {openMenu && menuAction && (
        <SelectionToolbarMenu
          key={`${node.id}-${menuAction.id}`}
          anchor={openMenu.anchor}
          nodeKind={node.type}
          id={menuId}
          label={
            openMenu.grid ? t("canvas.selection.gridSplit") : menuAction.label
          }
          role={openMenu.grid ? "dialog" : "menu"}
          initialFocus={openMenu.initialFocus}
          focusOnMount={!openMenu.hover}
          onPointerEnter={cancelClose}
          onPointerLeave={() => {
            if (!openMenu.hover) return;
            cancelClose();
            closeTimer.current = window.setTimeout(() => {
              closeTimer.current = null;
              setOpenMenu(null);
            }, 180);
          }}
          onClose={() => setOpenMenu(null)}
        >
          {openMenu.grid ? (
            <GridSplitOptions
              onCancel={() => {
                setOpenMenu(null);
                openMenu.anchor.focus({ preventScroll: true });
              }}
              onConfirm={(rows, columns) => {
                setOpenMenu(null);
                onGridSplit?.(rows, columns);
              }}
            />
          ) : (
            menuAction.options?.map((option) => (
              <Fragment key={option.id}>
                {option.section && (
                  <div className="cw-selection-section" role="separator" aria-label={option.section}>
                    {option.section}
                  </div>
                )}
                <TooltipButton
                  data-action={option.id}
                  role={option.checked === undefined ? "menuitem" : "menuitemradio"}
                  aria-checked={option.checked}
                  aria-label={option.label}
                  aria-description={option.setup ? t("canvas.selection.setup") : option.description}
                  label={
                    option.disabled
                      ? t("canvas.selection.unavailable", {
                          label: option.label,
                        })
                      : (option.description ?? option.label)
                  }
                  tooltipSide="right"
                  showTooltip={Boolean(option.disabled || locked)}
                  disabled={option.disabled || locked}
                  className="cw-selection-menu-item"
                  onClick={() => {
                    if (option.grid) setOpenMenu({ ...openMenu, grid: true });
                    else {
                      setOpenMenu(null);
                      option.run?.();
                    }
                  }}
                >
                  {option.swatch !== undefined ? (
                    <span
                      className={`cw-selection-swatch${option.swatch ? "" : " is-default"}`}
                      style={option.swatch ? { background: option.swatch } : undefined}
                      aria-hidden="true"
                    />
                  ) : (
                    <CanvasIcon name={option.icon} size={17} />
                  )}
                  <span>
                    <span>{option.label}</span>
                    {option.description && <small>{option.description}</small>}
                  </span>
                  {option.setup && (
                    <span className="cw-selection-setup-badge">{t("canvas.selection.setup")}</span>
                  )}
                  {(option.grid || option.setup) && <CanvasIcon name="chevronRight" size={13} />}
                  {option.checked && <CanvasIcon name="check" size={14} />}
                </TooltipButton>
              </Fragment>
            ))
          )}
        </SelectionToolbarMenu>
      )}
    </>
  );
}
