import { HTMLAttributes } from "react";

type Tone = "neutral" | "green" | "turmeric" | "up" | "down";

export type BadgeProps = HTMLAttributes<HTMLSpanElement> & {
  tone?: Tone;
};

const toneClass: Record<Tone, string> = {
  neutral: "border-sand text-ink bg-cream",
  green: "border-green text-green bg-cream",
  turmeric: "border-turmeric text-ink bg-cream",
  up: "border-up text-up bg-cream",
  down: "border-down text-down bg-cream",
};

export function Badge({
  tone = "neutral",
  className = "",
  children,
  ...props
}: BadgeProps) {
  return (
    <span
      className={[
        "inline-flex items-center border px-2.5 py-1 text-base font-body font-medium uppercase tracking-wide",
        toneClass[tone],
        className,
      ].join(" ")}
      {...props}
    >
      {children}
    </span>
  );
}
