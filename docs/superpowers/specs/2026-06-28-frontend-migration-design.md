# Frontend Engineering Migration — Design Spec

**Date**: 2026-06-28
**Status**: Approved
**Context**: Migrate web frontend from single-file Babel-standalone SPA to Vite-based modular React application.

## Problem Statement

The current frontend (`web/index.html`, 1900 lines) uses React 18 loaded via CDN with Babel standalone for in-browser JSX transpilation. This causes:

1. **Silent component failures** — React production build swallows errors with no console output
2. **Syntax workarounds** — Arrow functions, `.filter(Boolean)`, and ternary expressions frequently cause Babel standalone parse failures, forcing use of `function(){}` and other workarounds
3. **Single-file fragility** — A bracket mismatch anywhere breaks the entire application
4. **No dev tooling** — No hot reload, no ESLint, no syntax checking before browser load

## Decision

Migrate to **Vite + React 18 + CSS Modules**. Keep backend (FastAPI + SQLite) unchanged.

### Technology Stack

| Layer | Choice | Rationale |
|-------|--------|-----------|
| Build tool | Vite 6.x | Fastest JS bundler, native JSX support via SWC, 22M weekly downloads |
| UI framework | React 18.2 | Same as current, zero learning curve |
| CSS | CSS Modules | Scoped styles, Vite native support, no additional dependencies |
| Charts | Chart.js 4.4 | Already in use, unchanged |
| K-line | Lightweight Charts 4.1 | Already in use, unchanged |
| TypeScript | No | Would double migration complexity; keep JS with JSDoc comments |

### File Structure

```
web/
├── index.html              # Entry: div#root + script reference only
├── package.json            # Dependencies + scripts
├── vite.config.js          # Vite config (proxy /api to localhost:8000)
├── src/
│   ├── main.jsx            # ReactDOM.createRoot + App mount
│   ├── App.jsx             # Router (useState + switch) + Sidebar layout
│   ├── App.module.css      # Layout grid styles
│   ├── api.js              # API_BASE constant + apiFetch helper
│   ├── styles/
│   │   └── global.css      # CSS custom properties, .tag-* colors, .card, .btn
│   ├── pages/
│   │   ├── Dashboard.jsx   # Market overview + index cards + news feed
│   │   ├── Research.jsx    # Stock search + K-line + fundamentals
│   │   ├── Portfolio.jsx   # Holdings table + targets + add form
│   │   ├── Screen.jsx      # Z-ge screening (7 rules + results table)
│   │   ├── News.jsx        # News intelligence feed
│   │   ├── Record.jsx      # Judgment recording
│   │   ├── Review.jsx      # Review center + calibration chart
│   │   └── Calibration.jsx # Calibration report
│   └── components/
│       ├── Sidebar.jsx     # Navigation sidebar
│       ├── Tag.jsx         # Category/Type badge
│       ├── Stat.jsx        # KPI display (label + value)
│       └── KlineChart.jsx  # Lightweight Charts wrapper
```

### Migration Strategy

**Approach**: Mechanical extraction, not rewrite. Logic stays identical.

1. **Scaffold**: `npm create vite@latest web -- --template react`
2. **Extract pieces** in order:
   - CSS variables → `src/styles/global.css`
   - API helper → `src/api.js`
   - Components → individual files
   - Pages → individual files
   - App + Router → `src/App.jsx`
3. **Replace syntax**: All `React.createElement` → JSX (compiler handles it now)
4. **Arrow functions**: Restore `()=>{}` syntax throughout (no more Babel workarounds)
5. **Test**: Verify all 7 pages render, API calls work
6. **Add error boundary**: Wrap App in `<ErrorBoundary>` for crash visibility
7. **Add ESLint**: For bracket/syntax checking in editor

### What Does NOT Change

- Backend API (all 27 endpoints unchanged)
- Chart.js and Lightweight Charts CDN references (now npm packages)
- Portfolio data and database schema
- All `core/` Python modules
- Daily sync scripts

### Rollback Plan

Original `web/index.html` preserved at `web/index.bak.html`. If migration fails, restore and `git checkout` the original.

### Success Criteria

1. All 7 pages render without JavaScript errors
2. All API calls return expected data
3. Portfolio add/adjust/delete operations work
4. Chart.js charts render on Dashboard and Research pages
5. Lightweight Charts K-line renders on Research page
6. File hot-reload works during development (`npm run dev`)
