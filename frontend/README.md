# AppPilot frontend

Next.js 16 (App Router, TypeScript, Tailwind). Pages live in `src/app/`: Home, Assistant, Skills, Learn, Executions, Applications, Discover, Analytics, Settings. API client and hooks: `src/lib/`; shared components: `src/components/`.

```bash
npm install
npm run dev      # http://localhost:3000 (expects the API on http://127.0.0.1:8000, override with NEXT_PUBLIC_API_URL)
npm run lint && npx tsc --noEmit && npm run build
```

See the repository root README for the whole system.
