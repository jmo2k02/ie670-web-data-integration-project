import { expect, Page, test } from '@playwright/test';

const STAGES = ['dblp_unified', 'openalex_unified', 'overlap'];
const SAMPLES = ['dblp_dump', 'openalex_export', 'openalex_works'];
const PROD = STAGES.map((s) => `prod/${s}`);
const DEV = [...SAMPLES, ...STAGES].map((s) => `dev/${s}`);

// Materialize all on the run_pipeline job of a code location (prod or dev); returns when the run has ended.
async function materializeAll(page: Page, env: 'prod' | 'dev') {
  await page.goto(`/locations/${env}/jobs/run_pipeline`);
  await page.getByRole('button', { name: /Materialize all$/ }).click();
  await page.getByRole('link', { name: 'View', exact: true }).click();
  await expect(page).toHaveURL(/\/runs\//);
  await expect(page.getByText('Success', { exact: true }).first()).toBeVisible();
}

test('two code locations: prod with the sources and refresh jobs, dev with the samples', async ({ page }) => {
  await page.goto('/assets');
  for (const name of ['prod/dblp_dump', 'prod/openalex_export', 'prod/openalex_works', ...PROD, ...DEV]) {
    await expect(page.getByText(name.replace('/', ' / '), { exact: true }).first()).toBeVisible();
  }
  await expect(page.getByText(/New versions come only from the `refresh_dblp_dump` job/)).toBeVisible();
  await expect(page.getByText(/^Sample of the DBLP dump/)).toBeVisible();

  await page.goto('/locations/dev/jobs/run_pipeline');
  await expect(page.getByText('Run all dev stages, on small samples of the official prod data.', { exact: false }))
    .toBeVisible();
  await expect(page.getByRole('button', { name: 'View 6 assets' })).toBeVisible();
  await page.goto('/locations/prod/jobs/run_pipeline');
  await expect(page.getByRole('button', { name: 'View 3 assets' })).toBeVisible();
  await page.goto('/locations/prod/jobs/refresh_dblp_dump');
  await expect(page.getByText('Fetch a new version of prod/dblp_dump', { exact: false })).toBeVisible();
});

// Reuse needs committed code: with uncommitted changes in src/ every run computes (docs/pipeline-design.md, 6).
test('materialize the prod lineage, then again: the second run reuses every stage', async ({ page }) => {
  await materializeAll(page, 'prod');
  for (const stage of PROD) {
    await expect(page.getByText(new RegExp(`(New version|Reusing) ${stage}@`)).first()).toBeVisible();
  }

  await materializeAll(page, 'prod');
  for (const stage of PROD) {
    await expect(page.getByText(new RegExp(`Reusing ${stage}@`)).first()).toBeVisible();
  }
});

test('a dataset page shows the version, who made it and its metrics', async ({ page }) => {
  await materializeAll(page, 'prod');
  await page.goto('/assets/prod/overlap?view=events');
  await expect(page.getByRole('cell', { name: 'version', exact: true })).toBeVisible();
  await expect(page.getByText(/^prod\/overlap@\d{8}-\d{6}-[0-9a-f]{8}$/).first()).toBeVisible();
  await expect(page.getByRole('cell', { name: 'made by', exact: true })).toBeVisible();
  await expect(page.getByRole('cell', { name: 'confirmed_by_orcid', exact: true })).toBeVisible();
  await expect(page.getByRole('cell', { name: 'confirmed_by_doi', exact: true })).toBeVisible();
});

// tests/stack/seed.py makes the fixture's prod stages official, so dev has prod data to sample.
test('the dev lineage runs the stages on samples of the official prod data', async ({ page }) => {
  await materializeAll(page, 'dev');
  // the run log only renders its last lines; the earlier steps are checked on their dataset pages
  await expect(page.getByText(/(New version|Reusing) dev\/overlap@/).first()).toBeVisible();
  for (const stage of DEV.filter((s) => s !== 'dev/openalex_works')) {
    await page.goto(`/assets/${stage}?view=events`);
    const id = new RegExp(`^${stage.replace('/', '\\/')}@\\d{8}-\\d{6}-[0-9a-f]{8}$`);
    await expect(page.getByText(id).first()).toBeVisible();
  }
  await page.goto('/assets/dev/openalex_works?view=events');
  await expect(page.getByText('skipped: prod/openalex_works has no official version').first()).toBeVisible();

  await page.goto('/assets/dev/dblp_dump?view=events');
  await expect(page.getByRole('cell', { name: 'persons_with_orcid', exact: true })).toBeVisible();
  await expect(page.getByText(/^prod\/dblp_unified@\d{8}-\d{6}-[0-9a-f]{8}/).first()).toBeVisible();
  await page.goto('/assets/dev/overlap?view=events');
  await expect(page.getByText(/^dev\/overlap@\d{8}-\d{6}-[0-9a-f]{8}$/).first()).toBeVisible();
  await expect(page.getByRole('cell', { name: 'confirmed_by_orcid', exact: true })).toBeVisible();
});

test('the overlap dataset describes the DOI confirmation', async ({ page }) => {
  await page.goto('/assets/prod/overlap');
  await expect(page.getByText(/by DOI \(a DOI partner with at least min_shared_dois shared DOIs\)/).first())
    .toBeVisible();
});

test('the works refresh picks works by publication date', async ({ page }) => {
  await page.goto('/locations/prod/jobs/refresh_openalex_works/playground');
  await expect(page.getByText('publication_date:desc').first()).toBeVisible();
});
