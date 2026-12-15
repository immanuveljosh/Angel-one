import type { NextConfig } from "next";

// All broker access happens in the FastAPI backend. In development the browser talks to Next.js,
// which proxies /api/* to the backend so the session cookie stays first-party. In production the
// reverse proxy (nginx, see deploy/) routes /api and /ws to the backend and this rewrite is unused.
const BACKEND_URL = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";

// The browser may only talk to this origin (plus the market WebSocket origin when it is set
// explicitly for development). Next.js bootstrap scripts are inline, hence 'unsafe-inline'.
function wsOrigin(): string {
  try {
    const u = new URL(process.env.NEXT_PUBLIC_WS_URL ?? "");
    return `${u.protocol}//${u.host}`;
  } catch {
    return "";
  }
}
const isDev = process.env.NODE_ENV !== "production";
const CSP = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: blob:",
  "font-src 'self' data:",
  `connect-src 'self'${wsOrigin() ? ` ${wsOrigin()}` : ""}`,
  "frame-ancestors 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "object-src 'none'",
].join("; ");
const SECURITY_HEADERS = [
  { key: "Content-Security-Policy", value: CSP },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "no-referrer" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), payment=(), usb=()" },
];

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
  async headers() {
    return [{ source: "/:path*", headers: SECURITY_HEADERS }];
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
