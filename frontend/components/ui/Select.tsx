import { SelectHTMLAttributes, forwardRef } from "react";

export type SelectProps = SelectHTMLAttributes<HTMLSelectElement> & {
  label: string;
  options: ReadonlyArray<{ value: string; label: string }>;
  placeholder?: string;
};

export const Select = forwardRef<HTMLSelectElement, SelectProps>(
  function Select(
    { id, label, options, placeholder, className = "", disabled, ...props },
    ref,
  ) {
    const selectId = id ?? props.name ?? label.toLowerCase().replace(/\s+/g, "-");

    return (
      <label className="flex w-full flex-col gap-2 font-body text-ink">
        <span className="text-base font-medium text-ink">{label}</span>
        <select
          ref={ref}
          id={selectId}
          disabled={disabled}
          className={[
            "box-border min-h-12 w-full max-w-full appearance-none border border-sand bg-cream",
            "px-3 py-2.5 text-base leading-normal text-ink",
            "hover:border-ink focus:border-green",
            "disabled:cursor-not-allowed disabled:opacity-70",
            className,
          ].join(" ")}
          style={{
            color: "#1F2A1F",
            backgroundColor: "#FAF6EE",
            borderColor: "#F1E9D6",
            fontFamily: "var(--font-mukta), system-ui, sans-serif",
          }}
          {...props}
        >
          {placeholder ? (
            <option value="" disabled style={{ color: "#1F2A1F", backgroundColor: "#FAF6EE" }}>
              {placeholder}
            </option>
          ) : null}
          {options.map((option) => (
            <option
              key={option.value}
              value={option.value}
              style={{ color: "#1F2A1F", backgroundColor: "#FAF6EE" }}
            >
              {option.label}
            </option>
          ))}
        </select>
      </label>
    );
  },
);
