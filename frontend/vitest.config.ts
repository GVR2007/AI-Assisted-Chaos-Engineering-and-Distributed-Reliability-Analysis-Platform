import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

/**
 * Coverage floor applied to components and hooks, per task 1's acceptance.
 *
 * `perFile` matters: without it the thresholds are averaged across each glob,
 * so one wholly untested file hides behind its covered neighbours.
 */
const EIGHTY_PERCENT_PER_FILE = {
  statements: 80,
  branches: 80,
  functions: 80,
  lines: 80,
  perFile: true,
}

export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    coverage: {
      provider: 'v8',
      reporter: ['text', 'lcov'],
      include: ['src/**/*.{ts,tsx}'],
      // Entry point, test scaffolding and generated files are not gated.
      exclude: [
        'src/main.tsx',
        'src/vite-env.d.ts',
        'src/test/**',
        'src/**/*.test.{ts,tsx}',
        'src/**/_generated/**',
      ],
      thresholds: {
        // Global floor, so code that sits outside the globs below - or code
        // moved out of them by a rename - is still gated rather than silently
        // ungoverned.
        statements: 80,
        branches: 80,
        functions: 80,
        lines: 80,
        perFile: true,
        'src/components/**': EIGHTY_PERCENT_PER_FILE,
        'src/hooks/**': EIGHTY_PERCENT_PER_FILE,
      },
    },
  },
})
