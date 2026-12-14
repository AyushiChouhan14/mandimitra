import type { NextConfig } from "next";
import path from "path";

const nextConfig: NextConfig = {
  // Keep Turbopack rooted on this app, not a parent lockfile.
  turbopack: {
    root: path.join(__dirname),
  },
};

export default nextConfig;
