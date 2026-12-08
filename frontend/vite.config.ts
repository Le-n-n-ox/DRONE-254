import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": "http://127.0.0.1:2540",
      "/pay": "http://127.0.0.1:2540",
    },
  },
  build: {
    rollupOptions: {
      input: {
        main: "index.html",
        pay: "pay.html",
      },
    },
  },
});