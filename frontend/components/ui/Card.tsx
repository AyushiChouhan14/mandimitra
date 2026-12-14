import { HTMLAttributes } from "react";

export type CardProps = HTMLAttributes<HTMLElement> & {
  as?: "div" | "section" | "article";
  padded?: boolean;
};

export function Card({
  as: Tag = "div",
  padded = true,
  className = "",
  children,
  ...props
}: CardProps) {
  return (
    <Tag
      className={[
        "border border-sand bg-sand text-ink",
        padded ? "p-4 sm:p-5" : "",
        className,
      ].join(" ")}
      {...props}
    >
      {children}
    </Tag>
  );
}
