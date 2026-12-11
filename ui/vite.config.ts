import { resolve } from "node:path"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"
import { viteSingleFile } from "vite-plugin-singlefile"

// One self-contained HTML file: MCP Apps hosts frame it with a CSP that allows no outside origin.
export default defineConfig({
  plugins: [react(), tailwindcss(), viteSingleFile()],
  resolve: { alias: { "@": resolve(import.meta.dirname, "./src") } },
  build: { outDir: "dist", emptyOutDir: true, rollupOptions: { input: "editor.html" } },
})
