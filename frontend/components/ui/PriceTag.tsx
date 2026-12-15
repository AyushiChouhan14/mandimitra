import { HTMLAttributes } from "react";

type ChangeDirection = "up" | "down" | "flat";

export type PriceTagProps = HTMLAttributes<HTMLElement> & {
  label: string;
  /** Short clarifying hint shown under the label when space allows. */
  hint?: string;
  value: string;
  unit?: string;
  change?: string;
  direction?: ChangeDirection;
  size?: "md" | "lg";
};

const directionClass: Record<ChangeDirection, string> = {
  up: "text-up",
  down: "text-down",
  flat: "text-ink/70",
};

const directionMark: Record<ChangeDirection, string> = {
  up: "▲",
  down: "▼",
  flat: "–",
};

const valueClass = {
  md: "text-3xl sm:text-4xl",
  lg: "text-5xl sm:text-6xl",
} as const;

export function PriceTag({
  label,
  hint,
  value,
  unit = "₹/quintal",
  change,
  direction = "flat",
  size = "md",
  className = "",
  ...props
}: PriceTagProps) {
  return (
    <div
      className={["flex flex-col gap-2 text-ink", className].join(" ")}
      {...props}
    >
      <div className="flex min-w-0 flex-col gap-0.5 sm:flex-row sm:flex-wrap sm:items-baseline sm:gap-2">
        <p className="text-base font-body text-ink/80">{label}</p>
        {hint ? (
          <p className="hidden text-base text-ink/60 sm:inline sm:text-sm">
            ({hint})
          </p>
        ) : null}
      </div>
      <p
        className={[
          "rate-number font-semibold leading-none",
          valueClass[size],
        ].join(" ")}
      >
        {value}
        <span className="ml-2 text-base font-body font-normal text-ink/70">
          {unit}
        </span>
      </p>
      {change ? (
        <p
          className={[
            "rate-number text-base font-medium",
            directionClass[direction],
          ].join(" ")}
          aria-label={`${direction} ${change}`}
        >
          <span aria-hidden="true">{directionMark[direction]} </span>
          {change}
        </p>
      ) : null}
    </div>
  );
}
