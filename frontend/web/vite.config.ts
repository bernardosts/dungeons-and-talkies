/// <reference types="vitest/config" />
// Vite build config; vitest runs inline (jsdom, globals, tests/**).
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  test: {
    environment: "jsdom",
    globals: true,
    include: ["tests/**"],
  },
});