"use client";

import { useCallback, useEffect, useMemo, useState } from "react";

import { FavouriteStar } from "@/components/FavouriteStar";
import { useLanguage } from "@/components/LanguageProvider";
import { Badge, Button, Card, Select, Skeleton } from "@/components/ui";
import {
  ApiError,
  fetchCompare,
  fetchCrops,
  fetchMandis,
  formatRupees,
  netProfitRupees,
  toNumber,
  type ComparisonItem,
  type ComparisonResponse,
  type MandiItem,
} from "@/lib/api";
import {
  EMPTY_FAVOURITES,
  isFavourite,
  orderWithFavourites,
  readFavourites,
  toggleFavouriteName,
  writeFavourites,
  type Favourites,
} from "@/lib/favourites";
import { formatCropLabel } from "@/lib/i18n";

type ListState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "empty" }
  | { status: "ready"; crops: string[]; mandis: MandiItem[] };

type CompareState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "empty"; message: string }
  | { status: "ready"; data: ComparisonResponse };

export default function ComparePage() {
  const { copy } = useLanguage();
  const [lists, setLists] = useState<ListState>({ status: "loading" });
  const [crop, setCrop] = useState("");
  const [homeMandi, setHomeMandi] = useState("");
  const [quantity, setQuantity] = useState("10");
  const [transport, setTransport] = useState("2");
  const [handling, setHandling] = useState("20");
  const [compare, setCompare] = useState<CompareState | null>(null);
  const [listNonce, setListNonce] = useState(0);
  const [compareNonce, setCompareNonce] = useState(0);
  const [favourites, setFavourites] = useState<Favourites>(EMPTY_FAVOURITES);
  const [favouritesReady, setFavouritesReady] = useState(false);

  useEffect(() => {
    setFavourites(readFavourites());
    setFavouritesReady(true);
  }, []);

  const selectedHome = useMemo(() => {
    if (lists.status !== "ready") {
      return null;
    }
    return lists.mandis.find((item) => item.mandi === homeMandi) ?? null;
  }, [lists, homeMandi]);

  const district = selectedHome?.district ?? "";

  useEffect(() => {
    if (!favouritesReady) {
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const [cropResponse, mandiResponse] = await Promise.all([
          fetchCrops(),
          fetchMandis(),
        ]);
        if (cancelled) {
          return;
        }
        if (cropResponse.crops.length === 0 || mandiResponse.mandis.length === 0) {
          setLists({ status: "empty" });
          setCrop("");
          setHomeMandi("");
          return;
        }
        setLists({
          status: "ready",
          crops: cropResponse.crops,
          mandis: mandiResponse.mandis,
        });
        const stored = readFavourites();
        setCrop((current) => {
          if (current && cropResponse.crops.includes(current)) {
            return current;
          }
          const favCrop = stored.crops.find((name) =>
            cropResponse.crops.includes(name),
          );
          return favCrop ?? cropResponse.crops[0];
        });
        setHomeMandi((current) => {
          const names = mandiResponse.mandis.map((item) => item.mandi);
          if (current && names.includes(current)) {
            return current;
          }
          const favMandi = stored.mandis.find((name) => names.includes(name));
          return favMandi ?? names[0];
        });
      } catch (error) {
        if (cancelled) {
          return;
        }
        setLists({
          status: "error",
          message: error instanceof ApiError ? error.message : copy.listsError,
        });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [listNonce, copy.listsError, favouritesReady]);

  useEffect(() => {
    if (!crop || !district || !homeMandi) {
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const data = await fetchCompare(crop, district, homeMandi);
        if (!cancelled) {
          setCompare({ status: "ready", data });
        }
      } catch (error) {
        if (cancelled) {
          return;
        }
        if (error instanceof ApiError && error.status === 404) {
          setCompare({ status: "empty", message: copy.emptyCompare });
          return;
        }
        setCompare({
          status: "error",
          message:
            error instanceof ApiError
              ? error.message
              : "Could not load the comparison.",
        });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [crop, district, homeMandi, compareNonce, copy.emptyCompare]);

  const quantityValue = Number(quantity);
  const transportValue = Number(transport);
  const handlingValue = Number(handling);

  const rows = useMemo(() => {
    if (!compare || compare.status !== "ready") {
      return [];
    }
    return compare.data.mandis.map((item) => {
      const modal = toNumber(item.modal_price);
      const profit = netProfitRupees({
        modalPrice: modal,
        quantityQuintals: Number.isFinite(quantityValue) ? quantityValue : 0,
        distanceKm: item.distance_km,
        transportPerKmPerQuintal: Number.isFinite(transportValue) ? transportValue : 0,
        handlingPerQuintal: Number.isFinite(handlingValue) ? handlingValue : 0,
      });
      return { item, modal, profit };
    });
  }, [compare, quantityValue, transportValue, handlingValue]);

  const bestMandi = useMemo(() => {
    let bestName: string | null = null;
    let bestProfit = Number.NEGATIVE_INFINITY;
    for (const row of rows) {
      if (row.profit === null) {
        continue;
      }
      if (row.profit > bestProfit) {
        bestProfit = row.profit;
        bestName = row.item.mandi;
      }
    }
    return bestName;
  }, [rows]);

  const onCropChange = useCallback((value: string) => {
    setCrop(value);
    setCompare({ status: "loading" });
  }, []);

  const onHomeChange = useCallback((value: string) => {
    setHomeMandi(value);
    setCompare({ status: "loading" });
  }, []);

  const cropOptions =
    lists.status === "ready"
      ? orderWithFavourites(lists.crops, favourites.crops).map((name) => ({
          value: name,
          label: `${isFavourite(favourites.crops, name) ? "★ " : ""}${formatCropLabel(name, copy.crops)}`,
        }))
      : [];
  const mandiOptions =
    lists.status === "ready"
      ? orderWithFavourites(
          lists.mandis.map((item) => item.mandi),
          favourites.mandis,
        ).map((name) => {
          const item = lists.mandis.find((row) => row.mandi === name);
          const base = item ? `${item.mandi} · ${item.district}` : name;
          return {
            value: name,
            label: `${isFavourite(favourites.mandis, name) ? "★ " : ""}${base}`,
          };
        })
      : [];

  const toggleCropFavourite = useCallback(() => {
    if (!crop) {
      return;
    }
    setFavourites((current) => {
      const next = {
        ...current,
        crops: toggleFavouriteName(current.crops, crop),
      };
      writeFavourites(next);
      return next;
    });
  }, [crop]);

  const toggleMandiFavourite = useCallback(() => {
    if (!homeMandi) {
      return;
    }
    setFavourites((current) => {
      const next = {
        ...current,
        mandis: toggleFavouriteName(current.mandis, homeMandi),
      };
      writeFavourites(next);
      return next;
    });
  }, [homeMandi]);

  const showLoading =
    Boolean(crop && district && homeMandi) &&
    (compare === null || compare.status === "loading");

  return (
    <div className="flex min-w-0 flex-col gap-10">
      <header className="flex max-w-2xl flex-col gap-3">
        <h1 className="break-words text-3xl sm:text-4xl">{copy.compareTitle}</h1>
        <p className="text-base leading-relaxed text-ink/80">{copy.compareSubtitle}</p>
      </header>

      <section className="flex flex-col gap-4" aria-live="polite">
        <div
          className="grid gap-6 sm:grid-cols-2"
          aria-busy={lists.status === "loading"}
        >
          <div className="flex items-end gap-2">
            <div className="min-w-0 flex-1">
              <Select
                label={copy.crop}
                name="crop"
                options={cropOptions}
                value={crop}
                placeholder={
                  lists.status === "loading" ? copy.loadingLists : copy.pickCrop
                }
                disabled={lists.status !== "ready"}
                onChange={(event) => onCropChange(event.target.value)}
              />
            </div>
            <FavouriteStar
              active={isFavourite(favourites.crops, crop)}
              disabled={!crop || lists.status !== "ready"}
              addLabel={copy.addToFavourites}
              removeLabel={copy.removeFromFavourites}
              onToggle={toggleCropFavourite}
            />
          </div>
          <div className="flex items-end gap-2">
            <div className="min-w-0 flex-1">
              <Select
                label={copy.homeMandi}
                name="home-mandi"
                options={mandiOptions}
                value={homeMandi}
                placeholder={
                  lists.status === "loading"
                    ? copy.loadingLists
                    : copy.pickHomeMandi
                }
                disabled={lists.status !== "ready"}
                onChange={(event) => onHomeChange(event.target.value)}
              />
            </div>
            <FavouriteStar
              active={isFavourite(favourites.mandis, homeMandi)}
              disabled={!homeMandi || lists.status !== "ready"}
              addLabel={copy.addToFavourites}
              removeLabel={copy.removeFromFavourites}
              onToggle={toggleMandiFavourite}
            />
          </div>
        </div>

        {lists.status === "loading" ? (
          <p className="text-base text-ink/70">{copy.loadingLists}</p>
        ) : null}

        {lists.status === "error" ? (
          <StatusPanel
            title={lists.message}
            actionLabel={copy.retry}
            onAction={() => {
              setLists({ status: "loading" });
              setListNonce((value) => value + 1);
            }}
          />
        ) : null}

        {lists.status === "empty" ? (
          <StatusPanel title={copy.emptyLists} />
        ) : null}
      </section>

      {lists.status === "ready" ? (
        <Card className="flex flex-col gap-5 p-6 sm:p-8">
          <div className="flex flex-col gap-2">
            <h2 className="text-xl sm:text-2xl">{copy.profitTitle}</h2>
            <p className="text-base text-ink/70">{copy.profitHint}</p>
          </div>
          <div className="grid gap-5 sm:grid-cols-3">
            <NumberField
              label={copy.quantity}
              name="quantity"
              value={quantity}
              onChange={setQuantity}
              min={0}
              step="0.1"
            />
            <NumberField
              label={copy.transport}
              name="transport"
              value={transport}
              onChange={setTransport}
              min={0}
              step="0.1"
            />
            <NumberField
              label={copy.handling}
              name="handling"
              value={handling}
              onChange={setHandling}
              min={0}
              step="1"
            />
          </div>
        </Card>
      ) : null}

      {showLoading ? (
        <Card className="flex flex-col gap-4 p-6 sm:p-8" aria-busy="true">
          <Skeleton className="h-6 w-48" />
          <Skeleton className="h-40 w-full" />
          <p className="sr-only">{copy.loadingCompare}</p>
        </Card>
      ) : null}

      {compare?.status === "error" ? (
        <StatusPanel
          title={compare.message}
          actionLabel={copy.retry}
          onAction={() => {
            setCompare({ status: "loading" });
            setCompareNonce((value) => value + 1);
          }}
        />
      ) : null}

      {compare?.status === "empty" ? <StatusPanel title={compare.message} /> : null}

      {compare?.status === "ready" ? (
        <section className="flex flex-col gap-4" aria-live="polite">
          <p className="text-base text-ink/70">
            {copy.dataAsOf}{" "}
            <time dateTime={compare.data.data_date} className="rate-number text-ink">
              {compare.data.data_date}
            </time>
            <span className="text-ink/50">
              {" "}
              · {compare.data.district}
              {selectedHome ? ` · from ${selectedHome.mandi}` : ""}
            </span>
          </p>
          <p className="text-base text-ink/60">{copy.missingCoords}</p>
          <Card padded={false} className="overflow-x-auto">
            <table className="w-full min-w-[40rem] border-collapse text-left text-base">
              <thead>
                <tr className="border-b border-sand bg-sand/40">
                  <th className="px-4 py-3 font-medium">{copy.colMandi}</th>
                  <th className="px-4 py-3 font-medium">{copy.colDistance}</th>
                  <th className="px-4 py-3 font-medium">{copy.colPrice}</th>
                  <th className="px-4 py-3 font-medium">{copy.colArrival}</th>
                  <th className="px-4 py-3 font-medium">{copy.colProfit}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map(({ item, modal, profit }) => (
                  <CompareRow
                    key={item.mandi}
                    item={item}
                    modal={modal}
                    profit={profit}
                    isBest={bestMandi === item.mandi}
                    bestLabel={copy.bestBadge}
                    kmLabel={copy.km}
                    approxLabel={copy.approxDistance}
                    unavailableLabel={copy.distanceUnavailable}
                  />
                ))}
              </tbody>
            </table>
          </Card>
        </section>
      ) : null}
    </div>
  );
}

function CompareRow({
  item,
  modal,
  profit,
  isBest,
  bestLabel,
  kmLabel,
  approxLabel,
  unavailableLabel,
}: {
  item: ComparisonItem;
  modal: number | null;
  profit: number | null;
  isBest: boolean;
  bestLabel: string;
  kmLabel: string;
  approxLabel: string;
  unavailableLabel: string;
}) {
  const distanceLabel = formatDistanceLabel(
    item,
    kmLabel,
    approxLabel,
    unavailableLabel,
  );

  return (
    <tr
      className={[
        "border-b border-sand last:border-b-0",
        isBest ? "bg-sand/50" : "bg-cream",
      ].join(" ")}
    >
      <td className="px-4 py-3 align-middle">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium text-ink">{item.mandi}</span>
          {isBest ? <Badge tone="turmeric">{bestLabel}</Badge> : null}
        </div>
      </td>
      <td className="rate-number px-4 py-3 align-middle text-ink/80">
        {distanceLabel}
      </td>
      <td className="rate-number px-4 py-3 align-middle">
        {modal === null ? "—" : `₹${formatRupees(modal)}`}
      </td>
      <td className="rate-number px-4 py-3 align-middle text-ink/80">
        {formatArrival(item.arrival_tonnes)}
      </td>
      <td className="rate-number px-4 py-3 align-middle font-medium">
        {profit === null ? "—" : `₹${formatRupees(profit)}`}
      </td>
    </tr>
  );
}

function formatArrival(value: string | number | null): string {
  const tonnes = toNumber(value);
  if (tonnes === null) {
    return "—";
  }
  return new Intl.NumberFormat("en-IN", {
    maximumFractionDigits: 1,
  }).format(tonnes);
}

function formatDistanceLabel(
  item: ComparisonItem,
  kmLabel: string,
  approxLabel: string,
  unavailableLabel: string,
): string {
  if (item.distance_km === null || item.distance_km === undefined) {
    return unavailableLabel;
  }
  const value = `${item.distance_km.toFixed(1)} ${kmLabel}`;
  if (item.coord_source === "district_centre") {
    return `${value} ${approxLabel}`;
  }
  return value;
}

function NumberField({
  label,
  name,
  value,
  onChange,
  min,
  step,
}: {
  label: string;
  name: string;
  value: string;
  onChange: (value: string) => void;
  min?: number;
  step?: string;
}) {
  return (
    <label className="flex flex-col gap-2 font-body text-ink">
      <span className="text-base font-medium">{label}</span>
      <input
        type="number"
        name={name}
        inputMode="decimal"
        min={min}
        step={step}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className="w-full border border-sand bg-cream px-3 py-2.5 text-base text-ink rate-number hover:border-ink focus:border-green"
      />
    </label>
  );
}

function StatusPanel({
  title,
  actionLabel,
  onAction,
}: {
  title: string;
  actionLabel?: string;
  onAction?: () => void;
}) {
  return (
    <Card className="flex flex-col items-start gap-4 border-dashed p-6 sm:p-8">
      <p className="max-w-xl text-base leading-relaxed text-ink/80">{title}</p>
      {actionLabel && onAction ? (
        <Button variant="secondary" onClick={onAction}>
          {actionLabel}
        </Button>
      ) : null}
    </Card>
  );
}
