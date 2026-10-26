import { defineConfig } from '@playwright/test';

// End-to-end tests of the pipeline UI on the local test stack (S3 + Postgres with made-up credentials):
//   docker compose -p wdi-test -f compose.yaml -f compose.test.yaml --env-file .env.test up -d --build --wait
//   npx playwright test
export default defineConfig({
  testDir: './e2e',
  timeout: 120_000,
  expect: { timeout: 60_000 },
  globalSetup: './e2e/global-setup.ts',
  use: { baseURL: 'http://127.0.0.1:3001', trace: 'retain-on-failure' },
});
