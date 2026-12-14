import { HTMLAttributes } from "react";

type ChangeDirection = "up" | "down" | "flat";

export type PriceTagProps = HTMLAttributes<HTMLElement> & {
  label: string;
  value: string;
  unit?: string;
  change?: string;
  direction?: ChangeDirection;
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

export function PriceTag({
  label,
  value,
  unit = "₹/quintal",
  change,
  direction = "flat",
  className = "",
  ...props
}: PriceTagProps) {
  return (
    <div
      className={["flex flex-col gap-1 text-ink", className].join(" ")}
      {...props}
    >
      <p className="text-sm font-body text-ink/80">{label}</p>
      <p className="rate-number text-3xl font-semibold leading-none sm:text-4xl">
        {value}
        <span className="ml-2 text-sm font-body font-normal text-ink/70">
          {unit}
        </span>
      </p>
      {change ? (
        <p
          className={[
            "rate-number text-sm font-medium",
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
