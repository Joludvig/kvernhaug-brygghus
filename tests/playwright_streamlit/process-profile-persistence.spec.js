// Regresjoner: lagret/importert prosessprofil må vises og lagres uendret,
// også etter språkbytte. Alle data er syntetiske.
'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const { test, expect } = require('@playwright/test');

const DIR = process.env.KBH_E2E_RECIPES_DIR;
const NAVN = 'E2E Prosessprofil';

const STEG = [
  { temperatur: 63, varighet: 40, stegtype: 'infusjon', kommentar: 'Lavere temperaturhvile' },
  { temperatur: 70, varighet: 30, stegtype: 'infusjon', kommentar: 'Høyere temperaturhvile' },
  { temperatur: 77, varighet: 10, stegtype: 'mashout', kommentar: 'Mashout — stopper enzymaktivitet' },
];
const KOMMENTARER = STEG.map((s) => s.kommentar);

const EGENDEFINERT = {
  process_id: 'egendefinert', navn: 'Min egen profil', beskrivelse: 'Syntetisk',
  vanskelighetsgrad: 'Middels', mash_steps: STEG, sparge_method: 'no_sparge', boil_minutes: 90,
  decoction_steps: null, reiterated_mash: null, anbefalte_stiler: [], utstyrsbegrensninger: '',
  forventet_paavirkning: '', ekstra_tid_min: 0, brukernotater: '',
};

// Desimaltall med vilje: JSON fra JavaScript skriver 20.0 som 20 (heltall).
function skrivOppskrift(prosess) {
  // Mappen slettes under: godta bare configens egen midlertidige mappe.
  if (path.dirname(DIR) !== path.resolve(os.tmpdir())
      || !path.basename(DIR).startsWith('kbh-e2e-process-profile-')) {
    throw new Error(`Nekter å slette ukjent oppskriftsmappe: ${DIR}`);
  }
  fs.rmSync(DIR, { recursive: true, force: true });
  fs.mkdirSync(DIR, { recursive: true });
  fs.writeFileSync(path.join(DIR, 'e2e_prosessprofil.json'), JSON.stringify({
    name: NAVN, batch_size: 20.5, efficiency: 0.75, brygger_stil: '',
    malts: [{ id: 'weyermann_pilsner', mengde: 5.5 }], hops: [], yeast: 'safale_us_05',
    stats: { og: 1.05, fg: 1.012, abv: 5.0, ibu: 20, ebc: 8 }, flavor_profile: {},
    process_profile: prosess,
  }));
}

function lagredeProfiler() {
  return fs.readdirSync(DIR).filter((f) => f.endsWith('.json'))
    .map((f) => JSON.parse(fs.readFileSync(path.join(DIR, f), 'utf-8')));
}
const lagret = (navn = NAVN) => lagredeProfiler().find((o) => o.name === navn)?.process_profile;

async function ro(page) {
  await page.waitForTimeout(700);
  await expect(page.locator('[data-testid="stStatusWidget"]')).toHaveCount(0, { timeout: 30_000 });
  await page.waitForTimeout(500);
}

const panel = (page) => page.locator('[role="tabpanel"]:visible').first();
const velger = (scope, etikett) => scope.locator('[data-testid="stSelectbox"]').filter({ hasText: etikett }).locator('input').first();
const bryggemaate = (page) => velger(panel(page), /Velg bryggemåte|brewing method|brew method|process/i);
const skylling = (page) => panel(page).locator('[data-testid="stSelectbox"]').filter({ hasText: /Skyllemetode|Sparg/i }).locator('input').last();
const koketid = (page) => panel(page).locator('[data-testid="stNumberInput"]').filter({ hasText: /Total koketid|Total boil time/ }).locator('input');

async function velg(page, felt, valg) {
  const alternativ = page.getByRole('option', { name: valg });
  // Ett klikk åpner ikke alltid listen rett etter en rerun -- prøv på nytt.
  await expect(async () => {
    if (!(await alternativ.isVisible())) await felt.press('ArrowDown');
    await expect(alternativ).toBeVisible({ timeout: 2000 });
  }).toPass({ timeout: 20_000 });
  await alternativ.click();
  await ro(page);
}

async function skriv(page, felt, verdi) {
  await felt.click();
  await felt.fill(String(verdi));
  await felt.press('Enter');
  await ro(page);
}

async function fane(page, navn) {
  await page.getByRole('tab', { name: navn }).click();
  await ro(page);
}

async function meskefelt(page) {
  const boks = panel(page).locator('[data-testid="stExpander"]').filter({ hasText: /Meskesteg|Mash steps/ }).first();
  if (!(await boks.locator('input').first().isVisible().catch(() => false))) {
    await boks.locator('summary').click();
    await ro(page);
  }
  return boks;
}
const kommentarer = async (page) => (await meskefelt(page)).locator('[data-testid="stTextInput"] input')
  .evaluateAll((felt) => felt.map((f) => f.value));

async function aapne(page) {
  await page.goto('/');
  await ro(page);
}

async function lastOppskrift(page) {
  await velg(page, velger(page.locator('[data-testid="stSidebar"]'), /Velg et brygg/), NAVN);
  await fane(page, /Bryggdag/);
}

async function engelsk(page) {
  await page.locator('[data-testid="stSidebar"]').getByText('English').click();
  await ro(page);
  await fane(page, /Brew ?day/i);
}

async function lagre(page, fanenavn = /Oppskrift|Recipe/, knapp = /Lagre endringer|Save changes/) {
  await fane(page, fanenavn);
  await page.getByRole('button', { name: knapp }).click();
  await ro(page);
}

test('lagret egendefinert profil vises og lagres uendret', async ({ page }) => {
  skrivOppskrift(EGENDEFINERT);
  await aapne(page);
  await lastOppskrift(page);
  await expect(koketid(page)).toHaveValue('90');
  await expect(skylling(page)).toHaveValue(/No-sparge/);

  await panel(page).getByText('Ønsker historisk autentisitet').click();
  await ro(page);
  await lagre(page);
  expect(lagret().boil_minutes).toBe(90);
  expect(lagret().sparge_method).toBe('no_sparge');
  expect(lagret().navn).toBe('Min egen profil');
});

test('redigering i engelsk UI lagrer ikke de oversatte kommentarene', async ({ page }) => {
  skrivOppskrift(null);
  await aapne(page);
  await lastOppskrift(page);
  // Bytt språk FØRST, så testen ikke også treffer språkbytte-feilen under.
  await engelsk(page);
  await velg(page, bryggemaate(page), /Hochkurz/);
  const tempFelt = (await meskefelt(page)).locator('[data-testid="stNumberInput"] input').first();
  await skriv(page, tempFelt, 61);
  await lagre(page);
  expect(lagret().process_id).toBe('egendefinert');
  expect(lagret().mash_steps.map((s) => s.temperatur)).toEqual([61, 70, 77]);
  expect(lagret().mash_steps.map((s) => s.kommentar)).toEqual(KOMMENTARER);
});

test('språkbytte beholder valgt profil ved neste redigering', async ({ page }) => {
  skrivOppskrift(null);
  await aapne(page);
  await lastOppskrift(page);
  await velg(page, bryggemaate(page), /Hochkurz/);
  await velg(page, skylling(page), /No-sparge/i);
  await engelsk(page);
  await skriv(page, koketid(page), 90);
  await lagre(page);
  const profil = lagret();
  expect(profil.mash_steps.map((s) => [s.temperatur, s.stegtype]))
    .toEqual([[63, 'infusjon'], [70, 'infusjon'], [77, 'mashout']]);
  expect(profil.boil_minutes).toBe(90);
  expect(profil.sparge_method).toBe('no_sparge');
});

test('flytt og dupliser meskesteg bevarer redigeringer og rekkefølge', async ({ page }) => {
  skrivOppskrift(null);
  await aapne(page);
  await lastOppskrift(page);
  await velg(page, bryggemaate(page), /Hochkurz/);
  const knapp = async (ikon, rad) => {
    const boks = await meskefelt(page);
    await boks.getByRole('button', { name: ikon }).nth(rad).click();
    await ro(page);
  };
  const temp = async (rad) => (await meskefelt(page))
    .locator('[data-testid="stNumberInput"]').filter({ hasText: /Temp/ }).nth(rad).locator('input');

  // Første redigering av en standardprofil (forfremmer og bytter ut
  // knappene): skriv uten Enter og trykk rett på flytt. Verken verdien
  // eller klikket skal gå tapt.
  await (await temp(0)).fill('64');
  await knapp('⬇️', 0);
  // Profilen er nå egendefinert. Samme øvelse med dupliser.
  await (await temp(2)).fill('76');
  await knapp('📄', 2);
  await engelsk(page);
  await knapp('⬆️', 3);
  await lagre(page);

  const profil = lagret();
  expect(profil.process_id).toBe('egendefinert');
  expect(profil.mash_steps.map((s) => s.temperatur)).toEqual([70, 64, 76, 76]);
  expect(profil.mash_steps.map((s) => s.kommentar))
    .toEqual([KOMMENTARER[1], KOMMENTARER[0], KOMMENTARER[2], KOMMENTARER[2]]);
});

test('importert egendefinert profil erstatter aktiv profil og lagres komplett', async ({ page }) => {
  const trinn = [
    { uttak_liter: null, fra_temp_c: 63, til_temp_c: 70, koketid_min: 12, kommentar: 'Første uttak' },
    { uttak_liter: 6, fra_temp_c: 70, til_temp_c: 76, koketid_min: 10, kommentar: 'Andre uttak' },
  ];
  skrivOppskrift(null);
  await aapne(page);
  await lastOppskrift(page);
  await velg(page, bryggemaate(page), /Hochkurz/);

  const sidebar = page.locator('[data-testid="stSidebar"]');
  await sidebar.getByText('Importer .kbhrecipe-fil').click();
  await sidebar.locator('input[type="file"]').last().setInputFiles({
    name: 'e2e.kbhrecipe', mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify({
      format: 'kbhrecipe', version: 1, exportedAt: '2026-12-19T00:00:00Z', generator: 'test',
      recipe: {
        recipeSchemaVersion: 1, navn: 'E2E Importert', volum: 20.5, effektivitet: 75,
        malt: [{ id: 'weyermann_pilsner', mengde: 5.5 }], humle: [], gjaerId: 'safale_us_05',
        prosess: { ...EGENDEFINERT, navn: 'Importert profil', decoction_steps: trinn },
      },
    })),
  });
  await ro(page);
  await sidebar.getByRole('button', { name: /Analyser \.kbhrecipe/ }).click();
  await ro(page);
  await sidebar.getByRole('button', { name: /Importer som ny oppskrift/ }).click();
  await ro(page);

  await fane(page, /Bryggdag/);
  await expect(koketid(page)).toHaveValue('90');
  await expect(skylling(page)).toHaveValue(/No-sparge/);
  await lagre(page, /Oppskrift/, /Lagre som ny kopi/);

  const profil = lagret('E2E Importert');
  expect(profil.navn).toBe('Importert profil');
  expect(profil.boil_minutes).toBe(90);
  expect(profil.sparge_method).toBe('no_sparge');
  expect(profil.decoction_steps).toEqual(trinn);
});
