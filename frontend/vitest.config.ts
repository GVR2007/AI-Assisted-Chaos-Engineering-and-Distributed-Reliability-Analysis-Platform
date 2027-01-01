import react from '@vitejs/plugin-react'
import { defineConfig } from 'vitest/config'

/** Coverage floor applied to components and hooks, per task 1's acceptance. */
const EIGHTY_PERCENT = {
  statements: 80,
  branches: 80,
  functions: 80,
  lines: 80,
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
        'src/components/**': EIGHTY_PERCENT,
        'src/hooks/**': EIGHTY_PERCENT,
      },
    },
  },
})
