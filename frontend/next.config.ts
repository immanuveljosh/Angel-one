import type { NextConfig } from "next";

// All broker access happens in the FastAPI backend. In development the browser talks to Next.js,
// which proxies /api/* to the backend so the session cookie stays first-party. In production the
// reverse proxy (nginx, see deploy/) routes /api and /ws to the backend and this rewrite is unused.
const BACKEND_URL = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  output: "standalone",
  cacheComponents: true,
  partialPrefetching: true,
  poweredByHeader: false,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async rewrites() {
    return [
      { source: "/api/:path*", destination: `${BACKEND_URL}/api/:path*` },
      { source: "/readyz", destination: `${BACKEND_URL}/readyz` },
      { source: "/healthz", destination: `${BACKEND_URL}/healthz` },
    ];
  },
};

export default nextConfig;
