import { HTMLAttributes } from "react";

export type SkeletonProps = HTMLAttributes<HTMLDivElement> & {
  className?: string;
};

export function Skeleton({ className = "", ...props }: SkeletonProps) {
  return (
    <div
      className={["animate-pulse border border-sand bg-sand/60", className].join(" ")}
      aria-hidden="true"
      {...props}
    />
  );
}
