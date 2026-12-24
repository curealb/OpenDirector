import type { LocalH3SpacePlan } from "../../backend/localH3.ts";
import { formatGiB, spaceHasActivePlan } from "../../backend/localH3Space.ts";
import { useT } from "../../i18n/I18nProvider.tsx";

export function DeploymentSpacePlan({
  plan,
  pending = false,
  error = false,
  errorMessage = "",
  onRecheck,
  disabled = false,
  showRecheck = true,
}: {
  plan: LocalH3SpacePlan | null | undefined;
  pending?: boolean;
  error?: boolean;
  errorMessage?: string;
  onRecheck?: () => void;
  disabled?: boolean;
  showRecheck?: boolean;
}) {
  const t = useT();
  const hasPlan = Boolean(plan && spaceHasActivePlan(plan));
  const environmentBytes = plan?.runtime.longTermBytes ?? 0;
  return (
    <div
      className="cw-local-space cw-local-space-plan"
      aria-live="polite"
      aria-label={t("models.localH3.spaceHeading")}
    >
      <p>
        <strong>{t("models.localH3.spaceHeading")}</strong>
      </p>
      {pending && <p>{t("localModels.disk.checking")}</p>}
      {error && (
        <>
          <p className="cw-local-space-deficit">{t("localModels.disk.failed")}</p>
          {errorMessage && <p className="cw-local-hint">{errorMessage}</p>}
        </>
      )}
      {plan && (
        <>
          <p>
            {t("models.localH3.spaceSummary", {
              download: formatGiB(plan.totals.newDownloadBytes),
              longTerm: formatGiB(plan.totals.longTermBytes),
              peak: formatGiB(plan.totals.installPeakBytes),
            })}
          </p>
          {hasPlan && plan.runtime.state === "ready" && (
            <p>
              {t("models.localH3.runtimeReady", {
                size: formatGiB(plan.runtime.cachedBytes),
              })}
            </p>
          )}
          {hasPlan &&
            plan.runtime.state === "partial" &&
            (plan.runtime.remainingDownloadBytes === 0 ? (
              <p>{t("localModels.space.runtimeArchivesCached")}</p>
            ) : (
              <p>
                {t("models.localH3.runtimePartial", {
                  size: formatGiB(plan.runtime.remainingDownloadBytes),
                })}
              </p>
            ))}
          {hasPlan && plan.runtime.state === "missing" && (
            <p>
              {t("models.localH3.runtimeMissing", {
                size: formatGiB(plan.runtime.remainingDownloadBytes),
              })}
            </p>
          )}
          {hasPlan && plan.runtime.state === "ready" && (
            <p className="cw-local-hint">
              {t("models.localH3.spaceReadyHint", {
                environment: formatGiB(environmentBytes),
              })}
            </p>
          )}
          {hasPlan && plan.runtime.state !== "ready" && (
            <p className="cw-local-hint">
              {t("models.localH3.spaceReserveHint", {
                environment: formatGiB(environmentBytes),
                reserve: formatGiB(plan.runtime.reserveBytes),
              })}
            </p>
          )}
          {hasPlan && (
            <p className="cw-local-hint">
              {t("localModels.space.weightTrafficHint")}
            </p>
          )}
          {plan.volumes.map((row, index) => (
            <p
              key={index}
              role={row.deficitBytes > 0 ? "alert" : "status"}
              className={
                row.deficitBytes > 0 ? "cw-local-space-deficit" : undefined
              }
            >
              {t("models.localH3.volumePlan", {
                volume: row.volume,
                download: formatGiB(row.newDownloadBytes),
                longTerm: formatGiB(row.longTermBytes),
                peak: formatGiB(row.installPeakBytes),
                free: formatGiB(row.freeBytes),
              })}
              {row.deficitBytes > 0 &&
                " " +
                  t("localModels.disk.short", {
                    amount: formatGiB(row.deficitBytes),
                  })}
            </p>
          ))}
          {hasPlan &&
            plan.totals.cachedBytes > 0 &&
            formatGiB(plan.totals.cachedBytes) !== formatGiB(0) && (
              <p className="cw-local-hint">
                {t("models.localH3.cachedHint", {
                  size: formatGiB(plan.totals.cachedBytes),
                })}
              </p>
            )}
        </>
      )}
      {showRecheck && onRecheck && (
        <button
          type="button"
          className="cw-settings-button"
          disabled={disabled}
          onClick={onRecheck}
        >
          {t("localModels.disk.recheck")}
        </button>
      )}
    </div>
  );
}
