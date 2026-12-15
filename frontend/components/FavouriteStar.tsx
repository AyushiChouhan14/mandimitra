"use client";

type FavouriteStarProps = {
  active: boolean;
  disabled?: boolean;
  addLabel: string;
  removeLabel: string;
  onToggle: () => void;
};

/** Large tap target; labels come from en/hi copy. */
export function FavouriteStar({
  active,
  disabled = false,
  addLabel,
  removeLabel,
  onToggle,
}: FavouriteStarProps) {
  return (
    <button
      type="button"
      disabled={disabled}
      aria-pressed={active}
      aria-label={active ? removeLabel : addLabel}
      title={active ? removeLabel : addLabel}
      onClick={onToggle}
      className={[
        "inline-flex h-12 w-12 shrink-0 items-center justify-center border border-sand bg-cream",
        "text-2xl leading-none text-turmeric",
        "hover:border-ink focus-visible:border-green focus-visible:outline-none",
        "disabled:cursor-not-allowed disabled:opacity-50",
      ].join(" ")}
    >
      <span aria-hidden="true">{active ? "★" : "☆"}</span>
    </button>
  );
}
