import { ButtonHTMLAttributes, forwardRef } from "react";

type Variant = "primary" | "secondary" | "ghost";
type Size = "sm" | "md" | "lg";

export type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: Variant;
  size?: Size;
};

const variantClass: Record<Variant, string> = {
  primary: "bg-green text-cream border-green hover:bg-ink",
  secondary: "bg-cream text-ink border-sand hover:border-ink",
  ghost: "bg-transparent text-ink border-transparent hover:border-sand",
};

const sizeClass: Record<Size, string> = {
  sm: "px-3 py-1.5 text-base",
  md: "px-4 py-2 text-base",
  lg: "px-5 py-3 text-lg",
};

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(
  function Button(
    { className = "", variant = "primary", size = "md", type = "button", ...props },
    ref,
  ) {
    return (
      <button
        ref={ref}
        type={type}
        className={[
          "inline-flex items-center justify-center gap-2 border font-body font-medium",
          "disabled:cursor-not-allowed disabled:opacity-50",
          "transition-colors",
          variantClass[variant],
          sizeClass[size],
          className,
        ].join(" ")}
        {...props}
      />
    );
  },
);
