"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { useLanguage } from "@/components/LanguageProvider";
import { Button } from "@/components/ui";

const links = [
  { href: "/", key: "home" as const },
  { href: "/compare", key: "compare" as const },
  { href: "/ask", key: "ask" as const },
  { href: "/alerts", key: "alerts" as const },
];

export function SiteNav() {
  const pathname = usePathname();
  const { copy, locale, toggleLocale } = useLanguage();

  return (
    <header className="border-b border-sand bg-cream">
      <div className="mx-auto flex max-w-5xl flex-col gap-3 px-4 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-6">
        <div className="flex items-baseline justify-between gap-4 sm:block">
          <Link
            href="/"
            className="font-display text-2xl font-semibold text-ink no-underline sm:text-3xl"
          >
            {copy.brand}
          </Link>
          <Button
            variant="secondary"
            size="sm"
            className="sm:hidden"
            onClick={toggleLocale}
            aria-label={copy.languageAria}
            lang={locale === "en" ? "hi" : "en"}
          >
            {copy.language}
          </Button>
        </div>

        <nav
          aria-label={copy.navAria}
          className="flex min-w-0 flex-wrap items-center gap-1 sm:gap-2"
        >
          {links.map((link) => {
            const active =
              link.href === "/"
                ? pathname === "/"
                : pathname.startsWith(link.href);
            return (
              <Link
                key={link.href}
                href={link.href}
                className={[
                  "max-w-full border px-3 py-1.5 text-base font-body no-underline",
                  active
                    ? "border-ink bg-sand text-ink"
                    : "border-transparent text-ink hover:border-sand",
                ].join(" ")}
                aria-current={active ? "page" : undefined}
              >
                {copy[link.key]}
              </Link>
            );
          })}
          <Button
            variant="secondary"
            size="sm"
            className="ml-auto hidden sm:inline-flex"
            onClick={toggleLocale}
            aria-label={copy.languageAria}
            lang={locale === "en" ? "hi" : "en"}
          >
            {copy.language}
          </Button>
        </nav>
      </div>
    </header>
  );
}
