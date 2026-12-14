import { useEffect, useMemo, useRef, useState } from "react";
import { AssetMedia } from "../library/useAssetMedia.tsx";
import { useI18n } from "../../i18n/I18nProvider.tsx";
import type { MessageKey } from "../../i18n/types.ts";
import {
  MOTION_STYLE_PRESETS,
  type MotionData,
  type MotionInputData,
  type MotionStylePresetKey,
} from "./motionPresets.ts";
export { MOTION_STYLE_PRESETS, type MotionStylePresetKey };
import {
  resolveClipMediaChoiceIndex,
  type MotionWebClipComputedStyle,
  type MotionWebClipInfo,
  type MotionWebClipOverride,
} from "./motionWebDoc.ts";

export interface MotionInspectorPanelProps {
  draft: MotionData;
  clips: MotionWebClipInfo[];
  time: number;
  busy: boolean;
  selectedClips: MotionWebClipInfo[];
  hoveredElementId?: string | null;
  computedStyles?: Record<string, MotionWebClipComputedStyle>;
  connectedImages: MotionInputData[];
  connectedVideos: MotionInputData[];
  connectedAudios: MotionInputData[];
  selectedStyleKey: MotionStylePresetKey | null;
  onSelectStyleKey: (key: MotionStylePresetKey | null) => void;
  onUpdateDraft: (updater: (prev: MotionData) => MotionData, coalesceTag?: string) => void;
  onPatchClip: (id: string, patch: Partial<MotionWebClipOverride>, coalesceTag?: string) => void;
  onResetClip: (id: string) => void;
  onInsertText: () => void;
  onInsertMedia: (kind: "image" | "video", index: number, item: MotionInputData) => void;
  onSelectIds?: (ids: string[], autoSeekIfOffPlayhead?: boolean) => void;
  onHoverElement?: (id: string | null) => void;
}

type InspectorTab = "details" | "media" | "text" | "style";

function clamp(v: number, lo: number, hi: number): number {
  if (!Number.isFinite(v)) return lo;
  return Math.max(lo, Math.min(hi, v));
}

export function MotionInspectorPanel({
  draft,
  clips,
  time,
  busy,
  selectedClips,
  hoveredElementId,
  computedStyles,
  connectedImages,
  connectedVideos,
  connectedAudios,
  selectedStyleKey,
  onSelectStyleKey,
  onUpdateDraft,
  onPatchClip,
  onResetClip,
  onInsertText,
  onInsertMedia,
  onSelectIds,
  onHoverElement,
}: MotionInspectorPanelProps) {
  const { t } = useI18n();
  const [activeTab, setActiveTab] = useState<InspectorTab>("style");
  const selectionKey = selectedClips.map((c) => c.id).join(",");
  const prevSelectionKeyRef = useRef(selectionKey);

  useEffect(() => {
    const prevKey = prevSelectionKeyRef.current;
    prevSelectionKeyRef.current = selectionKey;
    if (selectionKey && selectionKey !== prevKey) {
      setActiveTab("details");
    }
  }, [selectionKey]);

  const safeDuration =
    typeof draft.duration === "number" && Number.isFinite(draft.duration) && draft.duration > 0
      ? draft.duration
      : 6;
  const safeTime = clamp(time, 0, safeDuration);

  const selectedIdSet = useMemo(() => new Set(selectedClips.map((c) => c.id)), [selectedClips]);
  const singleClip = selectedClips.length === 1 ? selectedClips[0] : null;
  const textClips = useMemo(() => clips.filter((c) => c.track === "text"), [clips]);

  const getEffectiveZ = (c: MotionWebClipInfo): number => {
    if (c.hasExplicitZIndex) return c.zIndex;
    const measured = computedStyles?.[c.id]?.zIndex;
    return typeof measured === "number" && Number.isFinite(measured) ? measured : c.zIndex;
  };

  const sortedLayers = useMemo(
    () => [...clips].sort((a, b) => getEffectiveZ(b) - getEffectiveZ(a) || b.orderIndex - a.orderIndex),
    [clips, computedStyles],
  );

  const applyClipPatch = (
    id: string,
    patch: Partial<MotionWebClipOverride>,
    coalesceTag?: string,
  ) => {
    onPatchClip(id, patch, coalesceTag);
  };

  const handleResetClipOverrides = (id: string) => {
    onResetClip(id);
  };

  const tabs: ReadonlyArray<{ id: InspectorTab; labelKey: MessageKey }> = [
    { id: "details", labelKey: "motion.inspector.tab.details" },
    { id: "media", labelKey: "motion.inspector.tab.media" },
    { id: "text", labelKey: "motion.inspector.tab.text" },
    { id: "style", labelKey: "motion.inspector.tab.style" },
  ];

  const mediaChoices = singleClip?.mediaKind === "image" ? connectedImages : connectedVideos;
  const resolvedMediaIndex = singleClip?.isMedia
    ? resolveClipMediaChoiceIndex(singleClip, mediaChoices)
    : undefined;
  const selectMediaValue =
    resolvedMediaIndex !== undefined
      ? String(resolvedMediaIndex)
      : singleClip?.mediaSlot === undefined && typeof singleClip?.mediaIndex === "number"
        ? String(singleClip.mediaIndex)
        : "";

  const audioVolume =
    typeof draft.audioVolume === "number" && Number.isFinite(draft.audioVolume)
      ? draft.audioVolume
      : 1;
  const videoAudioVolume =
    typeof draft.videoAudioVolume === "number" && Number.isFinite(draft.videoAudioVolume)
      ? draft.videoAudioVolume
      : 1;

  return (
    <aside className="cw-mi-panel">
      <div className="cw-mi-tabs" role="tablist">
        {tabs.map((tab) => {
          const isActive = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={isActive}
              data-inspector-tab={tab.id}
              className={`cw-mi-tab${isActive ? " is-active" : ""}`}
              onClick={() => setActiveTab(tab.id)}
            >
              {t(tab.labelKey)}
            </button>
          );
        })}
      </div>

      <div className="cw-mi-body">
        {activeTab === "details" && (
          <div className="cw-mi-pane" data-inspector-details-pane="true">
            {singleClip ? (
              <div className="cw-mi-section" data-inspector-selected-clip={singleClip.id}>
                <div className="cw-mi-section-head">
                  <span className="cw-mi-section-title" title={singleClip.name}>
                    {singleClip.name}
                  </span>
                  <span className="cw-mi-hint-tag">
                    {singleClip.start.toFixed(1)}–{singleClip.end.toFixed(1)}s
                  </span>
                </div>

                <div className="cw-mi-quick-row">
                  <button
                    type="button"
                    className={`cw-mi-mini-btn${singleClip.locked ? " is-accent" : ""}`}
                    data-inspector-lock="true"
                    disabled={busy}
                    onClick={() => applyClipPatch(singleClip.id, { locked: !singleClip.locked })}
                  >
                    {singleClip.locked ? `🔓 ${t("motion.el.unlock")}` : `🔒 ${t("motion.el.lock")}`}
                  </button>
                  <button
                    type="button"
                    className={`cw-mi-mini-btn${singleClip.hidden ? " is-accent" : ""}`}
                    data-inspector-hide="true"
                    disabled={busy}
                    onClick={() => applyClipPatch(singleClip.id, { hidden: !singleClip.hidden })}
                  >
                    {singleClip.hidden ? `👁 ${t("motion.el.show")}` : `⊘ ${t("motion.el.hide")}`}
                  </button>
                  <button
                    type="button"
                    className="cw-mi-mini-btn"
                    data-inspector-reset="true"
                    disabled={busy || !draft.web?.overrides?.[singleClip.id]}
                    onClick={() => handleResetClipOverrides(singleClip.id)}
                  >
                    ↺ {t("motion.el.resetAll")}
                  </button>
                </div>

                <div className="cw-mi-grid-2">
                  <label className="cw-mi-num-field">
                    <span>{t("motion.el.enterStart")}</span>
                    <input
                      type="number"
                      step={0.1}
                      min={0}
                      max={Math.max(0, Number((singleClip.end - 0.1).toFixed(2)))}
                      disabled={busy || singleClip.locked}
                      value={Number(singleClip.start.toFixed(2))}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        if (!Number.isFinite(val)) return;
                        const clamped = clamp(val, 0, Math.max(0, singleClip.end - 0.1));
                        applyClipPatch(
                          singleClip.id,
                          { start: Number(clamped.toFixed(2)) },
                          `ins-start:${singleClip.id}`,
                        );
                      }}
                    />
                  </label>
                  <label className="cw-mi-num-field">
                    <span>{t("motion.el.exitStart")}</span>
                    <input
                      type="number"
                      step={0.1}
                      min={Number((singleClip.start + 0.1).toFixed(2))}
                      max={safeDuration}
                      disabled={busy || singleClip.locked || !singleClip.hasExplicitEnd}
                      value={Number(singleClip.end.toFixed(2))}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        if (!Number.isFinite(val)) return;
                        const clamped = clamp(val, Math.min(safeDuration, singleClip.start + 0.1), safeDuration);
                        applyClipPatch(
                          singleClip.id,
                          { end: Number(clamped.toFixed(2)) },
                          `ins-end:${singleClip.id}`,
                        );
                      }}
                    />
                  </label>
                </div>

                <label className="cw-mi-check-row">
                  <input
                    type="checkbox"
                    disabled={busy || singleClip.locked}
                    checked={!singleClip.hasExplicitEnd}
                    onChange={(e) => {
                      if (e.target.checked) {
                        applyClipPatch(singleClip.id, { end: undefined, exitEffect: "none" });
                      } else {
                        const suggested = clamp(
                          Math.max(singleClip.start + 1.5, safeDuration - 0.5),
                          Math.min(safeDuration, singleClip.start + 0.25),
                          safeDuration,
                        );
                        applyClipPatch(singleClip.id, { end: Number(suggested.toFixed(2)) });
                      }
                    }}
                  />
                  <span>{t("motion.el.exitStayEnd")}</span>
                </label>

                <div className="cw-mi-grid-2">
                  <label className="cw-mi-num-field">
                    <span>{t("motion.el.enterDuration")}</span>
                    <input
                      type="number"
                      step={0.05}
                      min={0.05}
                      max={10}
                      disabled={busy || singleClip.locked}
                      value={Number(singleClip.enterDuration.toFixed(2))}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        if (!Number.isFinite(val)) return;
                        applyClipPatch(
                          singleClip.id,
                          { enterDuration: Number(clamp(val, 0.05, 10).toFixed(2)) },
                          `ins-edur:${singleClip.id}`,
                        );
                      }}
                    />
                  </label>
                  <label className="cw-mi-num-field">
                    <span>{t("motion.el.exitDuration")}</span>
                    <input
                      type="number"
                      step={0.05}
                      min={0.05}
                      max={10}
                      disabled={busy || singleClip.locked}
                      value={Number(singleClip.exitDuration.toFixed(2))}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        if (!Number.isFinite(val)) return;
                        applyClipPatch(
                          singleClip.id,
                          { exitDuration: Number(clamp(val, 0.05, 10).toFixed(2)) },
                          `ins-xdur:${singleClip.id}`,
                        );
                      }}
                    />
                  </label>
                </div>

                {singleClip.isMedia && (
                  <div className="cw-mi-grid-2">
                    <label className="cw-mi-num-field">
                      <span>{t("motion.el.mediaIndex")}</span>
                      <select
                        disabled={busy || singleClip.locked || mediaChoices.length === 0}
                        value={selectMediaValue}
                        onChange={(e) => {
                          if (e.target.value === "") return;
                          applyClipPatch(singleClip.id, { mediaIndex: Number(e.target.value) });
                        }}
                      >
                        {selectMediaValue === "" && (
                          <option value="">{singleClip.mediaSlot ?? "—"}</option>
                        )}
                        {mediaChoices.length > 0 ? (
                          mediaChoices.map((m, idx) => (
                            <option key={m.id} value={String(idx)}>
                              #{idx} {m.resource.title}
                            </option>
                          ))
                        ) : (
                          selectMediaValue !== "" && (
                            <option value={selectMediaValue}>
                              #{selectMediaValue}
                            </option>
                          )
                        )}
                      </select>
                    </label>
                    {singleClip.mediaKind === "video" ? (
                      <label className="cw-mi-num-field">
                        <span>{t("motion.el.mediaStartOffset")}</span>
                        <input
                          type="number"
                          step={0.1}
                          min={0}
                          max={3600}
                          disabled={busy || singleClip.locked}
                          value={Number(singleClip.mediaStartOffset.toFixed(2))}
                          onChange={(e) => {
                            const val = Number(e.target.value);
                            if (!Number.isFinite(val)) return;
                            applyClipPatch(
                              singleClip.id,
                              { mediaStartOffset: Number(clamp(val, 0, 3600).toFixed(2)) },
                              `ins-moff:${singleClip.id}`,
                            );
                          }}
                        />
                      </label>
                    ) : (
                      <label className="cw-mi-num-field">
                        <span>{t("motion.el.mediaFit")}</span>
                        <select
                          disabled={busy || singleClip.locked}
                          value={singleClip.fit}
                          onChange={(e) =>
                            applyClipPatch(singleClip.id, {
                              fit: e.target.value === "contain" ? "contain" : "cover",
                            })
                          }
                        >
                          <option value="cover">{t("motion.el.mediaFit.cover")}</option>
                          <option value="contain">{t("motion.el.mediaFit.contain")}</option>
                        </select>
                      </label>
                    )}
                  </div>
                )}

                <div className="cw-mi-grid-2">
                  <label className="cw-mi-num-field">
                    <span>{t("motion.el.offsetX")}</span>
                    <input
                      type="number"
                      step={4}
                      disabled={busy || singleClip.locked}
                      value={Math.round(singleClip.dx)}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        if (!Number.isFinite(val)) return;
                        applyClipPatch(
                          singleClip.id,
                          { dx: clamp(Math.round(val), -3840, 3840) },
                          `ins-dx:${singleClip.id}`,
                        );
                      }}
                    />
                  </label>
                  <label className="cw-mi-num-field">
                    <span>{t("motion.el.offsetY")}</span>
                    <input
                      type="number"
                      step={4}
                      disabled={busy || singleClip.locked}
                      value={Math.round(singleClip.dy)}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        if (!Number.isFinite(val)) return;
                        applyClipPatch(
                          singleClip.id,
                          { dy: clamp(Math.round(val), -2160, 2160) },
                          `ins-dy:${singleClip.id}`,
                        );
                      }}
                    />
                  </label>
                  <label className="cw-mi-num-field">
                    <span>{t("motion.el.scaleLabel")} (%)</span>
                    <input
                      type="number"
                      step={5}
                      min={10}
                      max={450}
                      disabled={busy || singleClip.locked}
                      value={Math.round(singleClip.scale * 100)}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        if (!Number.isFinite(val)) return;
                        applyClipPatch(
                          singleClip.id,
                          { scale: Number(clamp(val / 100, 0.1, 4.5).toFixed(3)) },
                          `ins-sc:${singleClip.id}`,
                        );
                      }}
                    />
                  </label>
                  <label className="cw-mi-num-field">
                    <span>{t("motion.el.rotation")}</span>
                    <input
                      type="number"
                      step={1}
                      min={-360}
                      max={360}
                      disabled={busy || singleClip.locked}
                      value={Math.round(singleClip.rotation)}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        if (!Number.isFinite(val)) return;
                        applyClipPatch(
                          singleClip.id,
                          { rotation: clamp(Math.round(val), -360, 360) },
                          `ins-rot:${singleClip.id}`,
                        );
                      }}
                    />
                  </label>
                  <label className="cw-mi-num-field">
                    <span>{t("motion.el.opacity")} (%)</span>
                    <input
                      type="number"
                      step={5}
                      min={0}
                      max={100}
                      disabled={busy || singleClip.locked}
                      value={Math.round(singleClip.opacity * 100)}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        if (!Number.isFinite(val)) return;
                        applyClipPatch(
                          singleClip.id,
                          { opacity: Number(clamp(val / 100, 0, 1).toFixed(3)) },
                          `ins-op:${singleClip.id}`,
                        );
                      }}
                    />
                  </label>
                  <label className="cw-mi-num-field">
                    <span>{t("motion.el.zIndex")}</span>
                    <input
                      type="number"
                      step={1}
                      min={-100}
                      max={1000}
                      disabled={busy || singleClip.locked}
                      value={getEffectiveZ(singleClip)}
                      onChange={(e) => {
                        const val = Number(e.target.value);
                        if (!Number.isFinite(val)) return;
                        applyClipPatch(
                          singleClip.id,
                          { zIndex: clamp(Math.round(val), -100, 1000) },
                          `ins-z:${singleClip.id}`,
                        );
                      }}
                    />
                  </label>
                </div>
              </div>
            ) : sortedLayers.length === 0 ? (
              <div className="cw-mi-section">
                <div className="cw-mi-empty is-compact">
                  <p>{t("motion.inspector.emptyGuide")}</p>
                </div>
              </div>
            ) : (
              <div className="cw-mi-section">
                <div className="cw-mi-empty is-compact">
                  <p>
                    {selectedClips.length > 1
                      ? t("motion.inspector.multiSelected", { count: selectedClips.length })
                      : t("motion.inspector.emptyHint")}
                  </p>
                </div>
              </div>
            )}

            {sortedLayers.length > 0 && (
              <div className="cw-mi-section">
                <div className="cw-mi-section-head">
                  <span className="cw-mi-section-title">
                    {t("motion.el.layersTitle")} ({sortedLayers.length})
                  </span>
                </div>
                <div className="cw-mi-layer-list" data-inspector-layers-list="true">
                  {sortedLayers.map((item) => {
                    const isSelected = selectedIdSet.has(item.id);
                    return (
                      <div
                        key={item.id}
                        className={`cw-mi-layer-row${isSelected ? " is-selected" : ""}${item.hidden ? " is-hidden" : ""}`}
                        data-layer-row-id={item.id}
                        onPointerEnter={() => onHoverElement?.(item.id)}
                        onPointerLeave={() => {
                          if (hoveredElementId === item.id) onHoverElement?.(null);
                        }}
                      >
                        <button
                          type="button"
                          className="cw-mi-layer-select"
                          onClick={() => onSelectIds?.([item.id], true)}
                        >
                          <span className={`cw-mi-segment-kind is-${item.track}`}>
                            {item.track === "text"
                              ? t("motion.el.type.text")
                              : item.track === "video"
                                ? t("motion.el.type.video")
                                : t("motion.el.type.motion")}
                          </span>
                          <span className="cw-mi-layer-name" title={item.name}>
                            {item.name}
                          </span>
                          <span className="cw-mi-layer-time">
                            {item.start.toFixed(1)}–{item.end.toFixed(1)}s
                          </span>
                        </button>
                        <button
                          type="button"
                          className={`cw-mi-layer-icon-btn${item.hidden ? " is-active" : ""}`}
                          data-layer-hide-id={item.id}
                          title={item.hidden ? t("motion.el.show") : t("motion.el.hide")}
                          aria-label={item.hidden ? t("motion.el.show") : t("motion.el.hide")}
                          disabled={busy}
                          onClick={() => applyClipPatch(item.id, { hidden: !item.hidden })}
                        >
                          {item.hidden ? "⊘" : "👁"}
                        </button>
                        <button
                          type="button"
                          className={`cw-mi-layer-icon-btn${item.locked ? " is-active" : ""}`}
                          data-layer-lock-id={item.id}
                          title={item.locked ? t("motion.el.unlock") : t("motion.el.lock")}
                          aria-label={item.locked ? t("motion.el.unlock") : t("motion.el.lock")}
                          disabled={busy}
                          onClick={() => applyClipPatch(item.id, { locked: !item.locked })}
                        >
                          {item.locked ? "🔒" : "🔓"}
                        </button>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        )}

        {activeTab === "text" && (
          <div className="cw-mi-pane">
            <div className="cw-mi-section">
              <div className="cw-mi-section-head">
                <span className="cw-mi-section-title">{t("motion.inspector.textTabTitle")}</span>
                <span className="cw-mi-hint-tag">
                  {t("motion.inspector.insertAtPlayhead")} · {safeTime.toFixed(1)}s
                </span>
              </div>
              <button
                type="button"
                className="cw-mi-action-btn is-accent"
                data-insert-default-text="true"
                disabled={busy}
                onClick={onInsertText}
              >
                {t("motion.inspector.addTextBtn")}
              </button>
            </div>

            <div className="cw-mi-section">
              <div className="cw-mi-section-head">
                <span className="cw-mi-section-title">
                  {t("motion.inspector.sceneTextsTitle", { count: textClips.length })}
                </span>
              </div>
              {textClips.length === 0 ? (
                <div className="cw-mi-empty is-compact">
                  <p>{t("motion.inspector.textEmpty")}</p>
                </div>
              ) : (
                <div className="cw-mi-segment-list" data-inspector-text-list="true">
                  {textClips.map((item) => {
                    const isHovered = hoveredElementId === item.id;
                    const isSelected = selectedIdSet.has(item.id);
                    const previewSnippet = item.text.trim();
                    return (
                      <button
                        key={item.id}
                        type="button"
                        className={`cw-mi-segment-item${isHovered || isSelected ? " is-hovered" : ""}${item.hidden ? " is-hidden" : ""}`}
                        data-text-list-id={item.id}
                        onPointerEnter={() => onHoverElement?.(item.id)}
                        onPointerLeave={() => {
                          if (hoveredElementId === item.id) onHoverElement?.(null);
                        }}
                        onClick={() => {
                          onHoverElement?.(null);
                          onSelectIds?.([item.id], true);
                        }}
                      >
                        <div className="cw-mi-segment-item-top">
                          <span className="cw-mi-segment-kind is-text">
                            {t("motion.el.type.text")}
                          </span>
                          <span className="cw-mi-segment-item-name" title={item.name}>
                            {item.name}
                          </span>
                          <span className="cw-mi-segment-item-time">
                            {item.start.toFixed(1)}–{item.end.toFixed(1)}s
                          </span>
                          <span className="cw-mi-segment-item-arrow" aria-hidden="true">
                            ›
                          </span>
                        </div>
                        {previewSnippet && previewSnippet !== item.name && (
                          <span className="cw-mi-segment-item-preview">{previewSnippet}</span>
                        )}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        )}

        {activeTab === "media" && (
          <div className="cw-mi-pane">
            <div className="cw-mi-section">
              <div className="cw-mi-section-head">
                <span className="cw-mi-section-title">
                  {t("motion.editor.refsTitle", {
                    count: connectedVideos.length + connectedImages.length + connectedAudios.length,
                  })}
                </span>
                <span className="cw-mi-hint-tag">{safeTime.toFixed(1)}s</span>
              </div>

              {connectedImages.length === 0 && connectedVideos.length === 0 ? (
                <div className="cw-mi-empty is-compact">
                  <p>{t("motion.inspector.noConnectedMedia")}</p>
                </div>
              ) : (
                <div className="cw-mi-media-list">
                  {connectedVideos.map((vid, idx) => (
                    <div key={vid.id} className="cw-mi-media-card">
                      <div className="cw-mi-media-thumb is-video">
                        <span>VID</span>
                      </div>
                      <div className="cw-mi-media-info">
                        <strong title={vid.resource.title}>{vid.resource.title}</strong>
                        <small>
                          {t("motion.el.media.video")} #{idx}
                          {typeof vid.resource.durationSeconds === "number" &&
                          Number.isFinite(vid.resource.durationSeconds)
                            ? ` · ${vid.resource.durationSeconds.toFixed(1)}s`
                            : ""}
                        </small>
                      </div>
                      <button
                        type="button"
                        className="cw-mi-mini-btn is-accent"
                        data-insert-media-id={vid.id}
                        disabled={busy}
                        onClick={() => onInsertMedia("video", idx, vid)}
                      >
                        + {t("motion.inspector.insertMediaClip")}
                      </button>
                    </div>
                  ))}

                  {connectedImages.map((img, idx) => (
                    <div key={img.id} className="cw-mi-media-card">
                      <div className="cw-mi-media-thumb">
                        {img.resource.src ? (
                          <AssetMedia as="img" src={img.resource.src} alt={img.resource.title} />
                        ) : (
                          <span>IMG</span>
                        )}
                      </div>
                      <div className="cw-mi-media-info">
                        <strong title={img.resource.title}>{img.resource.title}</strong>
                        <small>
                          {t("motion.el.media.image")} #{idx}
                        </small>
                      </div>
                      <button
                        type="button"
                        className="cw-mi-mini-btn is-accent"
                        data-insert-media-id={img.id}
                        disabled={busy}
                        onClick={() => onInsertMedia("image", idx, img)}
                      >
                        + {t("motion.inspector.insertMediaClip")}
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {(connectedAudios.length > 0 || connectedVideos.length > 0) && (
              <div className="cw-mi-section">
                <div className="cw-mi-section-title">{t("motion.editor.audioMixTitle")}</div>
                {connectedAudios.map((aud) => (
                  <div key={aud.id} className="cw-mi-audio-item">
                    <span>♪ {aud.resource.title}</span>
                    <small>{t("motion.editor.refsAudioHint")}</small>
                  </div>
                ))}
                <div className="cw-mi-slider-field">
                  <div className="cw-mi-slider-head">
                    <span>{t("motion.editor.bgmVolume")}</span>
                    <strong>{Math.round(audioVolume * 100)}%</strong>
                  </div>
                  <input
                    type="range"
                    min={0}
                    max={200}
                    step={5}
                    disabled={busy}
                    value={Math.round(audioVolume * 100)}
                    onChange={(e) =>
                      onUpdateDraft(
                        (prev) => ({ ...prev, audioVolume: Number(e.target.value) / 100 }),
                        "audio-vol",
                      )
                    }
                  />
                </div>
                <div className="cw-mi-slider-field">
                  <div className="cw-mi-slider-head">
                    <span>{t("motion.editor.videoAudioVolume")}</span>
                    <strong>{Math.round(videoAudioVolume * 100)}%</strong>
                  </div>
                  <input
                    type="range"
                    min={0}
                    max={200}
                    step={5}
                    disabled={busy}
                    value={Math.round(videoAudioVolume * 100)}
                    onChange={(e) =>
                      onUpdateDraft(
                        (prev) => ({ ...prev, videoAudioVolume: Number(e.target.value) / 100 }),
                        "video-audio-vol",
                      )
                    }
                  />
                </div>
                <button
                  type="button"
                  className="cw-mi-action-btn"
                  disabled={busy}
                  onClick={() =>
                    onUpdateDraft((prev) => ({
                      ...prev,
                      audioVolume: 0.85,
                      videoAudioVolume: 0.3,
                    }))
                  }
                >
                  {t("motion.editor.audioMixAuto")}
                </button>
              </div>
            )}
          </div>
        )}

        {activeTab === "style" && (
          <div className="cw-mi-pane">
            <div className="cw-mi-section">
              <div className="cw-mi-section-head">
                <span className="cw-mi-section-title">
                  {t("motion.inspector.stylePresetsTitle")}
                </span>
                {selectedStyleKey && (
                  <button
                    type="button"
                    className="cw-mi-mini-btn"
                    disabled={busy}
                    onClick={() => onSelectStyleKey(null)}
                  >
                    {t("motion.ai.styleClear")}
                  </button>
                )}
              </div>
              <div className="cw-mi-style-list" data-inspector-style-list="true">
                {MOTION_STYLE_PRESETS.map((preset) => {
                  const active = selectedStyleKey === preset.textKey;
                  return (
                    <button
                      key={preset.textKey}
                      type="button"
                      className={`cw-mi-style-card${active ? " is-active" : ""}`}
                      data-style-preset={preset.textKey}
                      aria-pressed={active}
                      disabled={busy}
                      onClick={() => onSelectStyleKey(active ? null : preset.textKey)}
                    >
                      <span className="cw-mi-style-swatches" aria-hidden="true">
                        {preset.swatches.map((hex) => (
                          <i key={hex} style={{ background: hex }} />
                        ))}
                      </span>
                      <span className="cw-mi-style-name">{t(preset.labelKey)}</span>
                      <span className="cw-mi-style-check" aria-hidden="true">
                        {active ? "✓" : ""}
                      </span>
                    </button>
                  );
                })}
              </div>
              <p className="cw-mi-tip">{t("motion.inspector.stylePresetHint")}</p>
            </div>
          </div>
        )}
      </div>
    </aside>
  );
}
