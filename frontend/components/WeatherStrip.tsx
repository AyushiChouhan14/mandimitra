"use client";

import { useEffect, useState } from "react";

import { useLanguage } from "@/components/LanguageProvider";
import { Card, Skeleton } from "@/components/ui";
import {
  ApiError,
  fetchWeather,
  type WeatherResponse,
} from "@/lib/api";

type WeatherState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "unavailable"; message: string }
  | { status: "ready"; data: WeatherResponse };

type WeatherStripProps = {
  mandi: string;
};

export function WeatherStrip({ mandi }: WeatherStripProps) {
  const { copy, locale } = useLanguage();
  const [state, setState] = useState<WeatherState>({ status: "loading" });

  useEffect(() => {
    if (!mandi) {
      return;
    }

    let cancelled = false;

    void (async () => {
      try {
        const data = await fetchWeather(mandi);
        if (!cancelled) {
          setState({ status: "ready", data });
        }
      } catch (error) {
        if (cancelled) {
          return;
        }
        if (error instanceof ApiError && error.status === 404) {
          setState({
            status: "unavailable",
            message: copy.weatherUnavailable,
          });
          return;
        }
        setState({
          status: "error",
          message:
            error instanceof ApiError ? error.message : copy.weatherError,
        });
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [mandi, copy.weatherUnavailable, copy.weatherError]);

  if (!mandi) {
    return null;
  }

  return (
    <Card className="flex flex-col gap-4 p-6 sm:p-8">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-xl sm:text-2xl">{copy.weatherTitle}</h2>
        {state.status === "ready" && state.data.coord_source === "district_centre" ? (
          <p className="text-base text-ink/60">{copy.weatherApprox}</p>
        ) : null}
      </div>

      {state.status === "loading" ? (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7" aria-busy="true">
          {Array.from({ length: 7 }).map((_, index) => (
            <Skeleton key={index} className="h-28 w-full" />
          ))}
          <p className="sr-only">{copy.weatherLoading}</p>
        </div>
      ) : null}

      {state.status === "error" || state.status === "unavailable" ? (
        <p className="text-base text-ink/70">{state.message}</p>
      ) : null}

      {state.status === "ready" ? (
        <>
          {state.data.rain_warning ? (
            <p
              className="border border-down bg-cream px-4 py-3 text-base text-down"
              role="status"
            >
              {copy.rainWarning}
            </p>
          ) : null}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7">
            {state.data.days.map((day) => (
              <DayCard
                key={day.date}
                date={day.date}
                tempMax={day.temp_max}
                tempMin={day.temp_min}
                rainProbability={day.rain_probability}
                rainLabel={copy.weatherRain}
                locale={locale}
              />
            ))}
          </div>
        </>
      ) : null}
    </Card>
  );
}

function DayCard({
  date,
  tempMax,
  tempMin,
  rainProbability,
  rainLabel,
  locale,
}: {
  date: string;
  tempMax: number;
  tempMin: number;
  rainProbability: number;
  rainLabel: string;
  locale: "en" | "hi";
}) {
  const weekday = weekdayLabel(date, locale);
  return (
    <article className="flex flex-col gap-2 border border-sand bg-cream p-3 text-ink">
      <p className="text-base font-medium text-ink/80">{weekday}</p>
      <p className="rate-number text-xl font-semibold leading-none sm:text-2xl">
        {formatTemp(tempMax)}°
        <span className="text-base font-normal text-ink/60">
          {" "}
          / {formatTemp(tempMin)}°
        </span>
      </p>
      <p className="flex items-center gap-1.5 text-base text-green">
        <RainMark />
        <span className="rate-number">
          {Math.round(rainProbability)}% {rainLabel}
        </span>
      </p>
    </article>
  );
}

function RainMark() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 14 14"
      aria-hidden="true"
      className="shrink-0 text-green"
    >
      <path
        d="M7 1.5C7 1.5 3.5 6 3.5 8.2a3.5 3.5 0 0 0 7 0C10.5 6 7 1.5 7 1.5Z"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
      />
    </svg>
  );
}

function weekdayLabel(isoDate: string, locale: "en" | "hi"): string {
  const parsed = new Date(`${isoDate}T12:00:00`);
  if (Number.isNaN(parsed.getTime())) {
    return isoDate;
  }
  return new Intl.DateTimeFormat(locale === "hi" ? "hi-IN" : "en-IN", {
    weekday: "short",
  }).format(parsed);
}

function formatTemp(value: number): string {
  return new Intl.NumberFormat("en-IN", {
    maximumFractionDigits: 0,
  }).format(Math.round(value));
}
