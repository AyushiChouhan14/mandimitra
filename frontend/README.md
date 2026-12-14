# MandiMitra frontend

Next.js App Router + TypeScript + Tailwind. Mandi rate-board chrome: flat cream cards, sand borders, Fraunces headings, Mukta body (Devanagari).

```bash
cp .env.example .env.local
npm install
npm run dev
```

Open http://127.0.0.1:3000. Point `NEXT_PUBLIC_API_BASE_URL` at the FastAPI server (default `http://127.0.0.1:8000`).

Home shows crop/mandi selectors, modal price vs 7 days ago, min–max range, a 30-day Recharts line (field green), and “data as of”. Reusable UI: Button, Card, PriceTag, Badge, Select, Skeleton.
