import { HTMLAttributes } from "react";

type ChangeDirection = "up" | "down" | "flat";

export type PriceTagProps = HTMLAttributes<HTMLElement> & {
  label: string;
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
      <p className="text-sm font-body text-ink/80 sm:text-base">{label}</p>
      <p
        className={[
          "rate-number font-semibold leading-none",
          valueClass[size],
        ].join(" ")}
      >
        {value}
        <span className="ml-2 text-sm font-body font-normal text-ink/70 sm:text-base">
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
