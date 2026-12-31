import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Static site: the check-up workflow writes data/*.json into public/ (pipeline/checkup.py, plus a copy of eval/eval.json).
// Relative base so it works under https://<user>.github.io/<repo>/.
export default defineConfig({
  base: "./",
  plugins: [react(), tailwindcss()],
});
