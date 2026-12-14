"use client";

import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { formatRupees } from "@/lib/api";

const FIELD_GREEN = "#2F5D3A";

type ChartPoint = {
  date: string;
  modal: number;
};

type PriceHistoryChartProps = {
  data: ChartPoint[];
  emptyLabel: string;
};

export function PriceHistoryChart({ data, emptyLabel }: PriceHistoryChartProps) {
  if (data.length === 0) {
    return (
      <div className="flex h-56 items-center justify-center border border-dashed border-sand text-base text-ink/70">
        {emptyLabel}
      </div>
    );
  }

  return (
    <div className="h-64 w-full sm:h-72">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
          <CartesianGrid stroke="#F1E9D6" strokeDasharray="3 3" vertical={false} />
          <XAxis
            dataKey="date"
            tick={{ fill: "#1F2A1F", fontSize: 11 }}
            tickFormatter={formatShortDate}
            minTickGap={28}
            axisLine={{ stroke: "#F1E9D6" }}
            tickLine={false}
          />
          <YAxis
            tick={{ fill: "#1F2A1F", fontSize: 11 }}
            tickFormatter={(value: number) => formatRupees(value)}
            width={56}
            axisLine={false}
            tickLine={false}
          />
          <Tooltip
            contentStyle={{
              background: "#FAF6EE",
              border: "1px solid #F1E9D6",
              borderRadius: 0,
              boxShadow: "none",
              fontFamily: "var(--font-mukta), system-ui, sans-serif",
            }}
            labelFormatter={(label) => String(label)}
            formatter={(value) => [
              `₹${formatRupees(typeof value === "number" ? value : Number(value))}`,
              "Modal",
            ]}
          />
          <Line
            type="monotone"
            dataKey="modal"
            stroke={FIELD_GREEN}
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 4, fill: FIELD_GREEN }}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

function formatShortDate(value: string): string {
  const parts = value.split("-");
  if (parts.length !== 3) {
    return value;
  }
  return `${parts[2]}/${parts[1]}`;
}
