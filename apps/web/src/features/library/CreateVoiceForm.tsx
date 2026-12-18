import { useEffect, useId, useRef, useState } from "react";
import {
  createVoice,
  type VoiceCapabilities,
  type VoiceRecord,
} from "../../backend/voices";
import { errorMessage } from "../../backend/api";
import { useI18n } from "../../i18n/I18nProvider";
import { CanvasIcon } from "../canvas/CanvasIcon";
import { withMediaDuration } from "../media-tools/editorMedia";

function newRecordingId() {
  return `local-${crypto.randomUUID()}`;
}

export function CreateVoiceForm({
  modelConfigId,
  capabilities,
  onBack,
  onCreated,
}: {
  modelConfigId: string;
  capabilities: VoiceCapabilities;
  onBack: () => void;
  onCreated: (voice: VoiceRecord) => Promise<void>;
}) {
  const { t } = useI18n();
  const prefix = useId();
  const [name, setName] = useState("");
  const [file, setFile] = useState<File>();
  const preview = useRef<HTMLAudioElement>(null);
  const [duration, setDuration] = useState<number>();
  const [refText, setRefText] = useState("");
  const [speakerDescription, setSpeakerDescription] = useState("");
  const [consent, setConsent] = useState(() =>
    capabilities.autoRecordingId ? newRecordingId() : "",
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const maxMB = capabilities.maxBytes / 1024 / 1024;
  const isVllm = capabilities.provider === "vllm_omni";
  const inputIssue = !file
    ? null
    : file.size === 0
      ? t("voiceLibrary.invalidAudio")
      : file.size > capabilities.maxBytes
        ? t("voiceLibrary.fileTooLarge", { size: maxMB })
        : !capabilities.formats.includes(
              file.name.split(".").at(-1)!.toLowerCase(),
            )
          ? t("voiceLibrary.fileFormat", {
              formats: capabilities.formats.join(", "),
            })
          : null;
  useEffect(() => {
    setDuration(undefined);
    setError("");
    const player = preview.current;
    if (!file || inputIssue || !player) return;
    const media = file.slice(0, file.size, "application/octet-stream");
    const objectUrl = URL.createObjectURL(media);
    const origin = `blob:${window.origin}/`;
    if (!objectUrl.startsWith(origin)) {
      URL.revokeObjectURL(objectUrl);
      setError(t("voiceLibrary.invalidAudio"));
      return;
    }
    const controller = new AbortController();
    player.src = origin + encodeURIComponent(objectUrl.slice(origin.length));
    withMediaDuration(
      { id: objectUrl, kind: "audio", title: file.name, src: objectUrl },
      controller.signal,
      t,
    ).then(
      (audio) => {
        if (!controller.signal.aborted) setDuration(audio.durationSeconds);
      },
      () => {
        if (!controller.signal.aborted)
          setError(t("voiceLibrary.invalidAudio"));
      },
    );
    return () => {
      controller.abort();
      player.removeAttribute("src");
      player.load();
      URL.revokeObjectURL(objectUrl);
    };
  }, [file, inputIssue, t]);
  const fileIssue =
    inputIssue ??
    (duration !== undefined &&
    ((capabilities.minSeconds !== null && duration < capabilities.minSeconds) ||
      (capabilities.maxSeconds !== null && duration > capabilities.maxSeconds))
      ? t("voiceLibrary.fileDuration")
      : null);
  return (
    <form
      className="cw-voice-create"
      onSubmit={async (event) => {
        event.preventDefault();
        if (!file || fileIssue || duration === undefined || busy) return;
        setBusy(true);
        setError("");
        try {
          const voice = await createVoice(modelConfigId, file, {
            connectionId: capabilities.connectionId,
            name: name.trim(),
            consent,
            refText: refText.trim(),
            speakerDescription: speakerDescription.trim(),
          });
          if (mounted.current) await onCreated(voice);
        } catch (failure) {
          if (mounted.current) setError(errorMessage(failure));
        } finally {
          if (mounted.current) setBusy(false);
        }
      }}
    >
      <div className="cw-voice-heading">
        <button
          className="cw-voice-back"
          type="button"
          disabled={busy}
          onClick={onBack}
          aria-label={t("voiceLibrary.back")}
          title={t("voiceLibrary.back")}
        >
          <CanvasIcon name="arrowLeft" size={17} />
        </button>
        <strong>{t("voiceLibrary.create")}</strong>
      </div>
      <div className="cw-voice-upload">
        <CanvasIcon name="audio" size={23} />
        <div>
          <label htmlFor={`${prefix}-file`}>
            {t("voiceLibrary.recording")}
          </label>
          <p>
            {!file
              ? t("voiceLibrary.uploadGuidance")
              : inputIssue || (duration === undefined && error)
                ? file.name
                : duration === undefined
                  ? t("voiceLibrary.checking")
                  : t("voiceLibrary.fileInfo", {
                      name: file.name,
                      size: (file.size / 1024 / 1024).toFixed(2),
                      seconds: duration.toFixed(1),
                    })}
          </p>
        </div>
        <span>
          <CanvasIcon name="upload" size={15} />
          {t(file ? "voiceLibrary.replaceFile" : "voiceLibrary.chooseFile")}
        </span>
        <input
          id={`${prefix}-file`}
          type="file"
          autoFocus
          accept={capabilities.formats.map((format) => `.${format}`).join(",")}
          required
          disabled={busy}
          aria-describedby={`${prefix}-requirements`}
          onChange={(event) => setFile(event.target.files?.[0])}
        />
      </div>
      <p
        id={`${prefix}-requirements`}
        hidden={duration !== undefined && !fileIssue}
      >
        {t("voiceLibrary.formats", {
          formats: capabilities.formats.join(", "),
          size: maxMB,
        })}
        {capabilities.minSeconds !== null && (
          <>
            {" "}
            ·{" "}
            {t("voiceLibrary.durationMin", {
              seconds: capabilities.minSeconds,
            })}
          </>
        )}
        {capabilities.maxSeconds !== null && (
          <>
            {" "}
            ·{" "}
            {t("voiceLibrary.durationMax", {
              seconds: capabilities.maxSeconds,
            })}
          </>
        )}
      </p>
      {file && !inputIssue && (
        <audio ref={preview} controls preload="metadata" />
      )}
      <div className="cw-voice-fields">
        <div>
          <label htmlFor={`${prefix}-name`}>{t("voiceLibrary.name")}</label>
          <input
            id={`${prefix}-name`}
            required
            maxLength={100}
            value={name}
            disabled={busy}
            onChange={(event) => setName(event.target.value)}
          />
        </div>
        {isVllm && (
          <div>
            {" "}
            <label htmlFor={`${prefix}-description`}>
              {t("voiceLibrary.description")}
            </label>
            <input
              id={`${prefix}-description`}
              maxLength={1000}
              value={speakerDescription}
              disabled={busy}
              onChange={(event) => setSpeakerDescription(event.target.value)}
            />
          </div>
        )}
      </div>
      {(capabilities.requiresTranscript || capabilities.acceptsTranscript) && (
        <>
          <label htmlFor={`${prefix}-transcript`}>
            {t(
              capabilities.requiresTranscript
                ? "voiceLibrary.transcript"
                : "voiceLibrary.transcriptOptional",
            )}
          </label>
          <textarea
            id={`${prefix}-transcript`}
            required={capabilities.requiresTranscript}
            maxLength={10000}
            rows={2}
            placeholder={t("voiceLibrary.transcriptHint")}
            value={refText}
            disabled={busy}
            onChange={(event) => setRefText(event.target.value)}
          />
        </>
      )}
      {isVllm && (
        <>
          <label htmlFor={`${prefix}-consent`}>
            {t(
              capabilities.autoRecordingId
                ? "voiceLibrary.localId"
                : "voiceLibrary.consent",
            )}
          </label>
          <div className="cw-voice-id">
            <input
              id={`${prefix}-consent`}
              required
              aria-describedby={
                capabilities.autoRecordingId ? `${prefix}-id-note` : undefined
              }
              value={consent}
              disabled={busy}
              onChange={(event) => setConsent(event.target.value)}
            />
            {capabilities.autoRecordingId && (
              <button
                className="cw-voice-regenerate"
                type="button"
                disabled={busy}
                onClick={() => setConsent(newRecordingId())}
              >
                <CanvasIcon name="refresh" size={15} />
                {t("voiceLibrary.regenerate")}
              </button>
            )}
          </div>
          {capabilities.autoRecordingId && (
            <p id={`${prefix}-id-note`}>{t("voiceLibrary.localIdNote")}</p>
          )}
        </>
      )}
      {(error || fileIssue) && (
        <p className="cw-voice-error" role="alert">
          {error || fileIssue}
        </p>
      )}
      {busy && <p role="status">{t("voiceLibrary.creating")}</p>}
      <div className="cw-voice-actions">
        <button
          type="submit"
          className="cw-voice-primary"
          disabled={
            busy ||
            !file ||
            !name.trim() ||
            duration === undefined ||
            Boolean(fileIssue) ||
            (isVllm && !consent.trim()) ||
            (capabilities.requiresTranscript && !refText.trim())
          }
        >
          {t("voiceLibrary.create")}
        </button>
      </div>
    </form>
  );
}
