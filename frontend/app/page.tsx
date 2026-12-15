"use client";

import { useCallback, useEffect, useMemo, useState } from "react";

import { FavouriteStar } from "@/components/FavouriteStar";
import { useLanguage } from "@/components/LanguageProvider";
import { MinMaxBar } from "@/components/MinMaxBar";
import { PriceHistoryChart } from "@/components/PriceHistoryChart";
import { SignalCard } from "@/components/SignalCard";
import { WeatherStrip } from "@/components/WeatherStrip";
import { Badge, Button, Card, PriceTag, Select, Skeleton } from "@/components/ui";
import {
  ApiError,
  changeVsDaysAgo,
  dailyModalSeries,
  fetchCrops,
  fetchLatestPrice,
  fetchMandis,
  fetchPriceHistory,
  formatRupees,
  toNumber,
  type HistoryResponse,
  type MandiItem,
  type PriceQuote,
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

type PriceState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "empty"; message: string }
  | {
      status: "ready";
      latest: PriceQuote;
      history: HistoryResponse;
    };

export default function HomePage() {
  const { copy } = useLanguage();
  const [lists, setLists] = useState<ListState>({ status: "loading" });
  const [crop, setCrop] = useState("");
  const [mandi, setMandi] = useState("");
  const [prices, setPrices] = useState<PriceState | null>(null);
  const [listNonce, setListNonce] = useState(0);
  const [priceNonce, setPriceNonce] = useState(0);
  const [favourites, setFavourites] = useState<Favourites>(EMPTY_FAVOURITES);
  const [favouritesReady, setFavouritesReady] = useState(false);

  // Read localStorage only after mount to avoid SSR/client hydration mismatch.
  useEffect(() => {
    setFavourites(readFavourites());
    setFavouritesReady(true);
  }, []);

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
          setMandi("");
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
        setMandi((current) => {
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
          message:
            error instanceof ApiError ? error.message : copy.listsError,
        });
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [listNonce, copy.listsError, favouritesReady]);

  useEffect(() => {
    if (!crop || !mandi) {
      return;
    }

    let cancelled = false;

    void (async () => {
      try {
        const [latest, history] = await Promise.all([
          fetchLatestPrice(crop, mandi),
          fetchPriceHistory(crop, mandi, 30),
        ]);
        if (cancelled) {
          return;
        }
        setPrices({ status: "ready", latest, history });
      } catch (error) {
        if (cancelled) {
          return;
        }
        if (error instanceof ApiError && error.status === 404) {
          setPrices({
            status: "empty",
            message: copy.emptyPrice,
          });
          return;
        }
        setPrices({
          status: "error",
          message:
            error instanceof ApiError ? error.message : copy.pricesError,
        });
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [crop, mandi, priceNonce, copy.emptyPrice, copy.pricesError]);

  const onCropChange = useCallback((value: string) => {
    setCrop(value);
    setPrices({ status: "loading" });
  }, []);

  const onMandiChange = useCallback((value: string) => {
    setMandi(value);
    setPrices({ status: "loading" });
  }, []);

  const retryLists = useCallback(() => {
    setLists({ status: "loading" });
    setListNonce((value) => value + 1);
  }, []);

  const retryPrices = useCallback(() => {
    setPrices({ status: "loading" });
    setPriceNonce((value) => value + 1);
  }, []);

  const series = useMemo(() => {
    if (!prices || prices.status !== "ready") {
      return [];
    }
    return dailyModalSeries(prices.history.prices);
  }, [prices]);

  const change = useMemo(() => changeVsDaysAgo(series, 7), [series]);

  const showPriceLoading =
    Boolean(crop && mandi) && (prices === null || prices.status === "loading");

  const modal =
    prices?.status === "ready" ? toNumber(prices.latest.modal_price) : null;
  const min =
    prices?.status === "ready" ? toNumber(prices.latest.min_price) : null;
  const max =
    prices?.status === "ready" ? toNumber(prices.latest.max_price) : null;

  const changeText =
    change === null
      ? copy.changeUnavailable
      : change.amount === 0
        ? copy.unchanged
        : `${change.amount > 0 ? "+" : "−"}${formatRupees(Math.abs(change.amount))} ${copy.changeVs7d}`;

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
    if (!mandi) {
      return;
    }
    setFavourites((current) => {
      const next = {
        ...current,
        mandis: toggleFavouriteName(current.mandis, mandi),
      };
      writeFavourites(next);
      return next;
    });
  }, [mandi]);

  return (
    <div className="flex min-w-0 flex-col gap-10">
      <header className="flex max-w-2xl flex-col gap-3">
        <h1 className="break-words text-3xl sm:text-4xl">{copy.boardTitle}</h1>
        <p className="text-base leading-relaxed text-ink/80">{copy.boardSubtitle}</p>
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
                label={copy.mandi}
                name="mandi"
                options={mandiOptions}
                value={mandi}
                placeholder={
                  lists.status === "loading" ? copy.loadingLists : copy.pickMandi
                }
                disabled={lists.status !== "ready"}
                onChange={(event) => onMandiChange(event.target.value)}
              />
            </div>
            <FavouriteStar
              active={isFavourite(favourites.mandis, mandi)}
              disabled={!mandi || lists.status !== "ready"}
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
            onAction={retryLists}
          />
        ) : null}

        {lists.status === "empty" ? (
          <StatusPanel title={copy.emptyLists} />
        ) : null}

        {lists.status === "ready" && (!crop || !mandi) ? (
          <p className="text-base text-ink/70">{copy.selectPrompt}</p>
        ) : null}
      </section>

      {showPriceLoading ? <HomeSkeleton label={copy.loadingPrices} /> : null}

      {prices?.status === "error" ? (
        <StatusPanel
          title={prices.message}
          actionLabel={copy.retry}
          onAction={retryPrices}
        />
      ) : null}

      {prices?.status === "empty" ? <StatusPanel title={prices.message} /> : null}

      {prices?.status === "ready" ? (
        <section className="flex flex-col gap-10" aria-live="polite">
          <SignalCard crop={crop} mandi={mandi} />

          <Card className="flex flex-col gap-8 p-6 sm:p-8">
            <PriceTag
              size="lg"
              label={copy.modalLabel}
              hint={copy.modalHint}
              value={formatRupees(modal)}
              change={changeText}
              direction={change?.direction ?? "flat"}
            />
            <MinMaxBar min={min} max={max} modal={modal} label={copy.rangeLabel} />
            <p className="flex flex-wrap items-center gap-2 text-base text-ink/70">
              <span>
                {copy.dataAsOf}{" "}
                <time dateTime={prices.latest.date} className="rate-number text-ink">
                  {prices.latest.date}
                </time>
                <span className="text-ink/50"> · {prices.latest.mandi}</span>
              </span>
              {prices.latest.is_stale ? (
                <Badge tone="down" className="normal-case tracking-normal">
                  {copy.dataOldBadge}
                </Badge>
              ) : null}
            </p>
          </Card>

          <Card className="flex flex-col gap-5 p-6 sm:p-8">
            <h2 className="text-xl sm:text-2xl">{copy.chartTitle}</h2>
            <PriceHistoryChart
              data={series.map((point) => ({
                date: point.date,
                modal: point.modal,
              }))}
              emptyLabel={copy.chartEmpty}
            />
            <p className="flex flex-wrap items-center gap-2 text-base text-ink/70">
              <span>
                {copy.dataAsOf}{" "}
                <time
                  dateTime={prices.history.data_date}
                  className="rate-number text-ink"
                >
                  {prices.history.data_date}
                </time>
              </span>
              {prices.history.is_stale ? (
                <Badge tone="down" className="normal-case tracking-normal">
                  {copy.dataOldBadge}
                </Badge>
              ) : null}
            </p>
          </Card>

          <WeatherStrip key={prices.latest.mandi} mandi={prices.latest.mandi} />
        </section>
      ) : null}
    </div>
  );
}

function HomeSkeleton({ label }: { label: string }) {
  return (
    <div className="flex flex-col gap-10" aria-busy="true" aria-live="polite">
      <Card className="flex flex-col gap-6 p-6 sm:p-8">
        <Skeleton className="h-4 w-28" />
        <Skeleton className="h-14 w-48 sm:h-16 sm:w-56" />
        <Skeleton className="h-4 w-40" />
        <Skeleton className="h-3 w-full" />
        <Skeleton className="h-4 w-36" />
      </Card>
      <Card className="flex flex-col gap-4 p-6 sm:p-8">
        <Skeleton className="h-6 w-40" />
        <Skeleton className="h-64 w-full" />
      </Card>
      <p className="sr-only">{label}</p>
    </div>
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
