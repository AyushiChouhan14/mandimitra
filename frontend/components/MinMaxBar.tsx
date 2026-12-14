import { formatRupees } from "@/lib/api";

type MinMaxBarProps = {
  min: number | null;
  max: number | null;
  modal: number | null;
  label?: string;
};

export function MinMaxBar({ min, max, modal, label = "Day range" }: MinMaxBarProps) {
  const hasRange = min !== null && max !== null && max > min;
  const hasModal = modal !== null && hasRange;
  const modalPct = hasModal ? ((modal - min) / (max - min)) * 100 : 50;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-baseline justify-between gap-3">
        <p className="text-base font-medium text-ink/80">{label}</p>
        <p className="rate-number text-base text-ink/70">
          {formatRupees(min)} – {formatRupees(max)}
        </p>
      </div>
      <div className="relative h-3 w-full border border-sand bg-cream">
        {hasRange ? (
          <div
            className="absolute inset-y-0 left-0 bg-green/25"
            style={{ width: "100%" }}
          />
        ) : (
          <div className="absolute inset-0 bg-sand/40" />
        )}
        {hasModal ? (
          <span
            className="absolute top-1/2 h-5 w-0.5 -translate-y-1/2 bg-green"
            style={{ left: `clamp(0%, ${modalPct}%, 100%)` }}
            title={`Modal ${formatRupees(modal)}`}
          />
        ) : null}
      </div>
      <div className="flex justify-between text-base text-ink/60">
        <span>Min</span>
        <span>Modal</span>
        <span>Max</span>
      </div>
    </div>
  );
}
