import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  // GitHub Pages serves the site from /Jobmap/, a server from /.
  base: process.env.VITE_BASE || "/",
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: process.env.VITE_API_PROXY_TARGET || "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    // MapLibre GL is inherently a ~900KB library -- that's the cost of
    // shipping a full vector-tile renderer, not something to chase away by
    // further code-splitting a single-page app whose one page IS the map.
    // Raising the warning threshold reflects that reality instead of
    // pretending a mapping library will ever fit under the default 500KB.
    chunkSizeWarningLimit: 1000,
    rollupOptions: {
      output: {
        // Splitting MapLibre into its own chunk, separate from app code and
        // from React, is a real win even though the warning threshold is
        // still exceeded: it means a browser that's already cached this
        // chunk from a previous visit doesn't re-download it just because
        // App.jsx or MapView.jsx changed. Vendor code (rarely changes) and
        // app code (changes often) age at very different rates.
        manualChunks: {
          maplibre: ["maplibre-gl"],
          vendor: ["react", "react-dom"],
        },
      },
    },
  },
});
