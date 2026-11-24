import { defineConfig, globalIgnores } from "eslint/config";
import js from "@eslint/js";
import tseslint from "typescript-eslint";
import next from "@next/eslint-plugin-next";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";

export default defineConfig([
  globalIgnores([
    "**/.next/**", "**/node_modules/**", "**/schema.d.ts", ".venv/**",
    "playwright-report/**", "test-results/**",
  ]),
  js.configs.recommended,
  tseslint.configs.recommended,
  { languageOptions: { globals: { ...globals.node, ...globals.browser } } },
  {
    files: ["apps/web/**/*.{ts,tsx}"],
    plugins: { "@next/next": next },
    settings: { next: { rootDir: "apps/web/" } },
    rules: { ...next.configs.recommended.rules, ...next.configs["core-web-vitals"].rules },
  },
  { ...reactHooks.configs.flat.recommended, files: ["apps/web/**/*.{ts,tsx}"] },
]);
