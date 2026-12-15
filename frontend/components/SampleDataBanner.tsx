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
      <div className="mx-auto flex max-w-5xl flex-col gap-2 sm:flex-row sm:items-center sm:gap-3">
        <Badge tone="turmeric" className="w-fit shrink-0">
          {copy.sampleDataBadge}
        </Badge>
        <p className="min-w-0 text-base leading-relaxed text-ink/80">
          {copy.sampleDataBody}
        </p>
      </div>
    </div>
  );
}
