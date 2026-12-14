"use client";

import { useEffect, useState } from "react";

import { useLanguage } from "@/components/LanguageProvider";
import { Badge } from "@/components/ui";
import { fetchHealth } from "@/lib/api";

export function SampleDataBanner() {
  const { copy } = useLanguage();
  const [sampleMode, setSampleMode] = useState(false);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const health = await fetchHealth();
        if (!cancelled) {
          setSampleMode(Boolean(health.sample_mode));
        }
      } catch {
        if (!cancelled) {
          setSampleMode(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  if (!sampleMode) {
    return null;
  }

  return (
    <div
      className="border-b border-turmeric bg-sand px-4 py-2 sm:px-6"
      role="status"
      aria-live="polite"
    >
      <div className="mx-auto flex max-w-5xl items-center gap-3">
        <Badge tone="turmeric">{copy.sampleDataBadge}</Badge>
        <p className="text-base text-ink/80">
          These numbers are fake practice data from sample.db — not live mandi
          prices.
        </p>
      </div>
    </div>
  );
}
