import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `/api` is proxied to the backend so the dev server and the built bundle use
// the same relative URLs. Without it the app would need a different base URL in
// development than in production, which is a thing to get wrong for no gain.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: true } },
  },
});
