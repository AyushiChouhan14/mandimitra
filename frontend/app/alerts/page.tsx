"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";

import { useLanguage } from "@/components/LanguageProvider";
import { Button, Card, Select } from "@/components/ui";
import {
  ApiError,
  createAlert,
  deleteAlert,
  fetchAlerts,
  fetchCrops,
  fetchLatestPrice,
  fetchMandis,
  formatRupees,
  toNumber,
  type AlertDirection,
  type AlertItem,
  type MandiItem,
} from "@/lib/api";
import { formatCropLabel } from "@/lib/i18n";

type ListsState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; crops: string[]; mandis: MandiItem[] };

type AlertsState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; active: AlertItem[]; triggered: AlertItem[] };

type HintState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "missing" }
  | { status: "ready"; price: number }
  | { status: "error"; message: string };

function alertApiMessage(
  error: unknown,
  fallback: string,
  messages: { auth: string; limit: string },
): string {
  if (!(error instanceof ApiError)) {
    return fallback;
  }
  if (error.status === 401) {
    return messages.auth;
  }
  if (error.status === 429) {
    return messages.limit;
  }
  return error.message || fallback;
}

export default function AlertsPage() {
  const { copy } = useLanguage();
  const [lists, setLists] = useState<ListsState>({ status: "loading" });
  const [alerts, setAlerts] = useState<AlertsState>({ status: "loading" });
  const [crop, setCrop] = useState("");
  const [mandi, setMandi] = useState("");
  const [target, setTarget] = useState("");
  const [direction, setDirection] = useState<AlertDirection>("above");
  const [hint, setHint] = useState<HintState>({ status: "idle" });
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [deletingId, setDeletingId] = useState<number | null>(null);

  const alertErrorCopy = useMemo(
    () => ({
      auth: copy.alertsAuthError,
      limit: copy.alertsLimitError,
    }),
    [copy.alertsAuthError, copy.alertsLimitError],
  );

  const loadAlerts = useCallback(async () => {
    setAlerts({ status: "loading" });
    try {
      const data = await fetchAlerts();
      setAlerts({
        status: "ready",
        active: data.active,
        triggered: data.triggered,
      });
    } catch (error) {
      setAlerts({
        status: "error",
        message: alertApiMessage(error, copy.alertsLoadError, alertErrorCopy),
      });
    }
  }, [alertErrorCopy, copy.alertsLoadError]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const [cropsRes, mandisRes] = await Promise.all([
          fetchCrops(),
          fetchMandis(),
        ]);
        if (cancelled) {
          return;
        }
        setLists({
          status: "ready",
          crops: cropsRes.crops,
          mandis: mandisRes.mandis,
        });
        if (cropsRes.crops.length > 0) {
          setCrop((prev) => prev || cropsRes.crops[0]);
        }
        if (mandisRes.mandis.length > 0) {
          setMandi((prev) => prev || mandisRes.mandis[0].mandi);
        }
      } catch (error) {
        if (!cancelled) {
          setLists({
            status: "error",
            message:
              error instanceof ApiError ? error.message : copy.alertsLoadError,
          });
        }
      }
    })();
    void loadAlerts();
    return () => {
      cancelled = true;
    };
  }, [copy.alertsLoadError, loadAlerts]);

  useEffect(() => {
    if (!crop || !mandi) {
      setHint({ status: "idle" });
      return;
    }
    let cancelled = false;
    setHint({ status: "loading" });
    void (async () => {
      try {
        const quote = await fetchLatestPrice(crop, mandi);
        if (cancelled) {
          return;
        }
        const price = toNumber(quote.modal_price);
        if (price === null) {
          setHint({ status: "missing" });
          return;
        }
        setHint({ status: "ready", price });
      } catch (error) {
        if (cancelled) {
          return;
        }
        if (error instanceof ApiError && error.status === 404) {
          setHint({ status: "missing" });
          return;
        }
        setHint({
          status: "error",
          message:
            error instanceof ApiError ? error.message : copy.alertsCurrentMissing,
        });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [crop, mandi, copy.alertsCurrentMissing]);

  const cropOptions =
    lists.status === "ready"
      ? lists.crops.map((name) => ({
          value: name,
          label: formatCropLabel(name, copy.crops),
        }))
      : [];
  const mandiOptions =
    lists.status === "ready"
      ? lists.mandis.map((item) => ({
          value: item.mandi,
          label: `${item.mandi} · ${item.district}`,
        }))
      : [];

  const directionOptions = useMemo(
    () => [
      { value: "above", label: copy.alertsDirectionAbove },
      { value: "below", label: copy.alertsDirectionBelow },
    ],
    [copy.alertsDirectionAbove, copy.alertsDirectionBelow],
  );

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setFormError(null);
    const price = Number(target);
    if (!crop || !mandi || !Number.isFinite(price) || price <= 0) {
      setFormError(copy.alertsCreateError);
      return;
    }
    setSaving(true);
    try {
      await createAlert({
        crop,
        mandi,
        target_price: price,
        direction,
      });
      setTarget("");
      await loadAlerts();
    } catch (error) {
      setFormError(alertApiMessage(error, copy.alertsCreateError, alertErrorCopy));
    } finally {
      setSaving(false);
    }
  }

  async function onDelete(id: number) {
    setDeletingId(id);
    setFormError(null);
    try {
      await deleteAlert(id);
      await loadAlerts();
    } catch (error) {
      setFormError(alertApiMessage(error, copy.alertsDeleteError, alertErrorCopy));
    } finally {
      setDeletingId(null);
    }
  }

  function directionLabel(value: string): string {
    return value === "below" ? copy.alertsBelowShort : copy.alertsAboveShort;
  }

  function hintText(): string | null {
    if (hint.status === "loading") {
      return copy.alertsCurrentLoading;
    }
    if (hint.status === "missing") {
      return copy.alertsCurrentMissing;
    }
    if (hint.status === "error") {
      return hint.message;
    }
    if (hint.status === "ready") {
      return copy.alertsCurrentHint.replace("{price}", formatRupees(hint.price));
    }
    return null;
  }

  return (
    <div className="flex min-w-0 flex-col gap-10">
      <header className="flex max-w-2xl flex-col gap-3">
        <h1 className="break-words text-3xl sm:text-4xl">{copy.alertsTitle}</h1>
        <p className="text-base leading-relaxed text-ink/80">{copy.alertsSubtitle}</p>
        <p className="text-base leading-relaxed text-ink/70">{copy.alertsNote}</p>
      </header>

      <Card className="flex flex-col gap-6 p-6 sm:p-8">
        <h2 className="text-xl sm:text-2xl">{copy.alertsFormTitle}</h2>
        <form className="flex flex-col gap-5" onSubmit={onSubmit}>
          <div className="grid gap-5 sm:grid-cols-2">
            <Select
              label={copy.crop}
              name="alert-crop"
              options={cropOptions}
              value={crop}
              placeholder={
                lists.status === "loading" ? copy.loadingLists : copy.pickCrop
              }
              disabled={lists.status !== "ready"}
              onChange={(event) => setCrop(event.target.value)}
            />
            <Select
              label={copy.mandi}
              name="alert-mandi"
              options={mandiOptions}
              value={mandi}
              placeholder={
                lists.status === "loading" ? copy.loadingLists : copy.pickMandi
              }
              disabled={lists.status !== "ready"}
              onChange={(event) => setMandi(event.target.value)}
            />
            <label className="flex w-full flex-col gap-2 font-body text-ink">
              <span className="text-base font-medium">{copy.alertsTargetPrice}</span>
              <input
                name="target_price"
                type="number"
                inputMode="decimal"
                min="1"
                step="1"
                required
                value={target}
                onChange={(event) => setTarget(event.target.value)}
                className="box-border min-h-12 w-full border border-sand bg-cream px-3 py-2.5 text-base text-ink rate-number hover:border-ink focus:border-green"
              />
            </label>
            <Select
              label={copy.alertsDirection}
              name="direction"
              options={directionOptions}
              value={direction}
              onChange={(event) =>
                setDirection(event.target.value as AlertDirection)
              }
            />
          </div>

          {hintText() ? (
            <p className="text-base text-ink/70" aria-live="polite">
              {hintText()}
            </p>
          ) : null}

          {formError ? (
            <p className="text-base text-down" role="alert">
              {formError}
            </p>
          ) : null}

          <div>
            <Button type="submit" disabled={saving || lists.status !== "ready"}>
              {saving ? copy.alertsCreating : copy.alertsCreate}
            </Button>
          </div>
        </form>
      </Card>

      <AlertListSection
        title={copy.alertsActiveTitle}
        empty={copy.alertsEmptyActive}
        items={alerts.status === "ready" ? alerts.active : []}
        loading={alerts.status === "loading"}
        error={alerts.status === "error" ? alerts.message : null}
        showTriggeredFields={false}
        directionLabel={directionLabel}
        onDelete={onDelete}
        deletingId={deletingId}
        copy={copy}
      />

      <AlertListSection
        title={copy.alertsTriggeredTitle}
        empty={copy.alertsEmptyTriggered}
        items={alerts.status === "ready" ? alerts.triggered : []}
        loading={alerts.status === "loading"}
        error={null}
        showTriggeredFields
        directionLabel={directionLabel}
        onDelete={onDelete}
        deletingId={deletingId}
        copy={copy}
      />
    </div>
  );
}

function AlertListSection({
  title,
  empty,
  items,
  loading,
  error,
  showTriggeredFields,
  directionLabel,
  onDelete,
  deletingId,
  copy,
}: {
  title: string;
  empty: string;
  items: AlertItem[];
  loading: boolean;
  error: string | null;
  showTriggeredFields: boolean;
  directionLabel: (value: string) => string;
  onDelete: (id: number) => void;
  deletingId: number | null;
  copy: {
    loadingLists: string;
    alertsColCrop: string;
    alertsColMandi: string;
    alertsColTarget: string;
    alertsColDirection: string;
    alertsColTriggeredPrice: string;
    alertsColTriggeredDate: string;
    alertsDelete: string;
    alertsDeleting: string;
    crops: Record<string, string>;
  };
}) {
  return (
    <Card className="flex flex-col gap-5 p-6 sm:p-8">
      <h2 className="text-xl sm:text-2xl">{title}</h2>
      {loading ? (
        <p className="text-base text-ink/70">{copy.loadingLists}</p>
      ) : null}
      {error ? (
        <p className="text-base text-down" role="alert">
          {error}
        </p>
      ) : null}
      {!loading && !error && items.length === 0 ? (
        <p className="text-base text-ink/70">{empty}</p>
      ) : null}
      {!loading && items.length > 0 ? (
        <ul className="flex flex-col divide-y divide-sand border border-sand">
          {items.map((item) => (
            <li
              key={item.id}
              className="flex flex-col gap-3 px-4 py-4 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="flex min-w-0 flex-col gap-1 text-base">
                <p className="font-medium text-ink">
                  {formatCropLabel(item.crop, copy.crops)} · {item.mandi}
                </p>
                <p className="text-ink/75">
                  {copy.alertsColTarget}:{" "}
                  <span className="rate-number text-ink">
                    ₹{formatRupees(toNumber(item.target_price))}
                  </span>
                  {" · "}
                  {copy.alertsColDirection}: {directionLabel(item.direction)}
                </p>
                {showTriggeredFields ? (
                  <p className="text-ink/75">
                    {copy.alertsColTriggeredPrice}:{" "}
                    <span className="rate-number text-ink">
                      ₹{formatRupees(toNumber(item.triggered_price))}
                    </span>
                    {item.triggered_price_date
                      ? ` · ${copy.alertsColTriggeredDate}: ${item.triggered_price_date}`
                      : null}
                  </p>
                ) : null}
              </div>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                disabled={deletingId === item.id}
                onClick={() => onDelete(item.id)}
              >
                {deletingId === item.id ? copy.alertsDeleting : copy.alertsDelete}
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
    </Card>
  );
}
