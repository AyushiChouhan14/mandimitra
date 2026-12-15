"use client";

import { useLanguage } from "@/components/LanguageProvider";
import { Card } from "@/components/ui";

export default function AlertsPage() {
  const { copy } = useLanguage();

  return (
    <Card className="p-6 sm:p-8">
      <h1 className="text-3xl break-words sm:text-4xl">{copy.alertsTitle}</h1>
      <p className="mt-2 text-base leading-relaxed text-ink/80">{copy.alertsSubtitle}</p>
    </Card>
  );
}
