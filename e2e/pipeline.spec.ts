import { expect, Page, test } from '@playwright/test';

const STAGES = ['dblp_unified', 'openalex_unified', 'overlap'];

async function materializeAll(page: Page) {
  await page.goto('/asset-groups');
  await page.getByRole('button', { name: /Materialize all \(3\)/ }).click();
  await page.getByRole('link', { name: 'View', exact: true }).click();
  await expect(page).toHaveURL(/\/runs\//);
  await expect(page.getByText('Success', { exact: true }).first()).toBeVisible();
}

test('the catalog lists sources and stages; only the stages can be materialized', async ({ page }) => {
  await page.goto('/assets');
  for (const name of ['dblp_dump', 'openalex_export', 'openalex_works', ...STAGES]) {
    await expect(page.getByText(name, { exact: true }).first()).toBeVisible();
  }
  await expect(page.getByText(/New versions come only from the `refresh_dblp_dump` job/)).toBeVisible();
  await page.goto('/asset-groups');
  await expect(page.getByRole('button', { name: /Materialize all \(3\)/ })).toBeVisible();
});

// Reuse needs committed code: with uncommitted changes in src/ every run computes (docs/pipeline-design.md, 6).
test('materialize all, then again: the second run reuses every stage', async ({ page }) => {
  await materializeAll(page);
  for (const stage of STAGES) {
    await expect(page.getByText(new RegExp(`(New version|Reusing) ${stage}@`)).first()).toBeVisible();
  }

  await materializeAll(page);
  for (const stage of STAGES) {
    await expect(page.getByText(new RegExp(`Reusing ${stage}@`)).first()).toBeVisible();
  }
});

test('a dataset page shows the version, who made it and its metrics', async ({ page }) => {
  await materializeAll(page);
  await page.goto('/assets/overlap?view=events');
  await expect(page.getByRole('cell', { name: 'version', exact: true })).toBeVisible();
  await expect(page.getByText(/^overlap@\d{8}-\d{6}-[0-9a-f]{8}$/).first()).toBeVisible();
  await expect(page.getByRole('cell', { name: 'made by', exact: true })).toBeVisible();
  await expect(page.getByRole('cell', { name: 'confirmed_by_orcid', exact: true })).toBeVisible();
});
