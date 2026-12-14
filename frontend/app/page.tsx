"use client";

import { useLanguage } from "@/components/LanguageProvider";
import { Badge, Card, PriceTag, Select } from "@/components/ui";

const sampleCrops = [
  { value: "soyabean", label: "Soyabean / सोयाबीन" },
  { value: "wheat", label: "Wheat / गेहूँ" },
  { value: "onion", label: "Onion / प्याज" },
];

const sampleMandis = [
  { value: "indore", label: "Indore / इंदौर" },
  { value: "ujjain", label: "Ujjain / उज्जैन" },
  { value: "dewas", label: "Dewas / देवास" },
];

export default function HomePage() {
  const { copy } = useLanguage();

  return (
    <div className="flex flex-col gap-6">
      <header className="flex flex-col gap-2 border-b border-sand pb-4">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-3xl sm:text-4xl">{copy.boardTitle}</h1>
          <Badge tone="turmeric">Sample</Badge>
        </div>
        <p className="max-w-2xl text-base text-ink/80">{copy.boardSubtitle}</p>
        <p className="text-sm text-ink/70">{copy.sampleNote}</p>
      </header>

      <div className="grid gap-4 sm:grid-cols-2">
        <Select label={copy.crop} name="crop" options={sampleCrops} defaultValue="soyabean" />
        <Select label={copy.mandi} name="mandi" options={sampleMandis} defaultValue="indore" />
      </div>

      <section
        aria-label={copy.boardTitle}
        className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3"
      >
        <Card>
          <PriceTag
            label="Modal"
            value="4,420"
            change="+80 from yesterday"
            direction="up"
          />
          <p className="mt-3 text-xs text-ink/60">
            {copy.lastUpdated}: 2026-12-14 · Indore
          </p>
        </Card>
        <Card>
          <PriceTag
            label="Min"
            value="4,150"
            change="−40 from yesterday"
            direction="down"
          />
        </Card>
        <Card className="sm:col-span-2 lg:col-span-1">
          <PriceTag label="Max" value="4,680" change="unchanged" direction="flat" />
        </Card>
      </section>

      <Card className="border-dashed">
        <h2 className="mb-2 text-xl">Compare · Ask · Alerts</h2>
        <p className="text-sm text-ink/80">
          Navigation stubs are ready. Wire live prices from the FastAPI backend next —
          this page only shows the rate-board chrome.
        </p>
      </Card>
    </div>
  );
}
