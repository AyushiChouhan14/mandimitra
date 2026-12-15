"use client";

import { useEffect, useState } from "react";

import { useLanguage } from "@/components/LanguageProvider";
import { Card, Skeleton } from "@/components/ui";
import {
  ApiError,
  fetchSignal,
  formatSignalRange,
  type SignalResponse,
} from "@/lib/api";

type SignalState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "empty"; message: string }
  | { status: "ready"; data: SignalResponse };

type SignalCardProps = {
  crop: string;
  mandi: string;
};

/** Word styles checked for WCAG AA on large text (≥3:1). */
function signalWordClass(signal: string): string {
  const key = signal.toLowerCase();
  if (key === "sell") {
    // Leaf green #2F5D3A on sand #F1E9D6 ≈ 6.3:1
    return "text-green";
  }
  if (key === "wait") {
    // Terracotta #C65D3B on sand #F1E9D6 ≈ 3.5:1 (AA large)
    return "text-down";
  }
  // Turmeric text on cream/sand fails (~1.9:1). Ink on turmeric ≈ 6.6:1.
  return "inline-block bg-turmeric px-3 py-1 text-ink sm:px-4 sm:py-1.5";
}

function signalLabel(
  signal: string,
  copy: {
    signalSell: string;
    signalWait: string;
    signalWatch: string;
  },
): string {
  const key = signal.toLowerCase();
  if (key === "sell") {
    return copy.signalSell;
  }
  if (key === "wait") {
    return copy.signalWait;
  }
  if (key === "watch") {
    return copy.signalWatch;
  }
  return signal;
}

export function SignalCard({ crop, mandi }: SignalCardProps) {
  const { copy, locale } = useLanguage();
  const [state, setState] = useState<SignalState>({ status: "loading" });

  useEffect(() => {
    if (!crop || !mandi) {
      return;
    }

    let cancelled = false;
    setState({ status: "loading" });

    void (async () => {
      try {
        const data = await fetchSignal(crop, mandi);
        if (!cancelled) {
          setState({ status: "ready", data });
        }
      } catch (error) {
        if (cancelled) {
          return;
        }
        if (error instanceof ApiError && error.status === 404) {
          setState({
            status: "empty",
            message: copy.signalEmpty,
          });
          return;
        }
        setState({
          status: "error",
          message:
            error instanceof ApiError ? error.message : copy.signalError,
        });
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [crop, mandi, copy.signalEmpty, copy.signalError]);

  if (!crop || !mandi) {
    return null;
  }

  return (
    <Card
      as="section"
      className="flex flex-col gap-6 p-6 sm:p-8"
      aria-labelledby="signal-heading"
    >
      {state.status === "loading" ? (
        <div className="flex flex-col gap-4" aria-busy="true">
          <Skeleton className="h-14 w-40 sm:h-16 sm:w-48" />
          <Skeleton className="h-5 w-56" />
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-5/6" />
          <Skeleton className="h-4 w-4/5" />
          <p className="sr-only">{copy.signalLoading}</p>
        </div>
      ) : null}

      {state.status === "error" || state.status === "empty" ? (
        <p className="text-base leading-relaxed text-ink/80">{state.message}</p>
      ) : null}

      {state.status === "ready" ? (
        <>
          <div className="flex flex-col gap-3">
            <p
              id="signal-heading"
              className={[
                "font-display text-5xl font-semibold tracking-tight sm:text-6xl",
                signalWordClass(state.data.signal),
              ].join(" ")}
            >
              {signalLabel(state.data.signal, copy)}
            </p>
            <p className="text-base text-ink/70">
              {copy.signalRangeLabel}{" "}
              <span className="rate-number text-lg text-ink">
                {formatSignalRange(
                  state.data.expected_range_low,
                  state.data.expected_range_high,
                  state.data.forecast,
                )}
              </span>
            </p>
          </div>

          <ol className="flex list-decimal flex-col gap-2 pl-5 text-base leading-relaxed text-ink/85">
            {state.data.reasons.slice(0, 3).map((reason) => {
              const text = locale === "hi" ? reason.hi : reason.en;
              return <li key={reason.en}>{text}</li>;
            })}
          </ol>

          <p className="border-t border-ink/10 pt-4 text-base leading-relaxed text-ink/70">
            {copy.signalDisclaimer}
          </p>
        </>
      ) : null}
    </Card>
  );
}
