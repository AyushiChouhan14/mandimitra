import { SelectHTMLAttributes, forwardRef } from "react";

export type SelectProps = SelectHTMLAttributes<HTMLSelectElement> & {
  label: string;
  options: ReadonlyArray<{ value: string; label: string }>;
  placeholder?: string;
};

export const Select = forwardRef<HTMLSelectElement, SelectProps>(
  function Select(
    { id, label, options, placeholder, className = "", ...props },
    ref,
  ) {
    const selectId = id ?? props.name ?? label.toLowerCase().replace(/\s+/g, "-");

    return (
      <label className="flex w-full flex-col gap-2 font-body text-ink">
        <span className="text-sm font-medium">{label}</span>
        <select
          ref={ref}
          id={selectId}
          className={[
            "w-full appearance-none border border-sand bg-cream px-3 py-2.5 text-base text-ink",
            "hover:border-ink focus:border-green disabled:cursor-not-allowed disabled:opacity-60",
            className,
          ].join(" ")}
          {...props}
        >
          {placeholder ? (
            <option value="" disabled>
              {placeholder}
            </option>
          ) : null}
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </label>
    );
  },
);
