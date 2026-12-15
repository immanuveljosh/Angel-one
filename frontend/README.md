# NIFTY Terminal frontend

Next.js 16 (App Router, React 19, Tailwind 4, shadcn/ui on Base UI, TanStack Query, Zustand,
Lightweight Charts 5). See the repository root `README.md` for setup, architecture and safety rules.

```bash
npm ci
cp .env.example .env.local   # BACKEND_URL / NEXT_PUBLIC_WS_URL for development
npm run dev                  # http://localhost:3000 (backend on :8000)
npm test && npm run typecheck && npm run lint && npm run build
```

The browser talks only to this application's backend (`/api/*` and `/ws/market`). It never receives
SmartAPI credentials or tokens.
