// Bryggemåte/prosessprofil -- ekte app.py i ekte nettleser. Egen config,
// samme mønster som playwright.streamlit.config.js: feilene som testes her
// (widgetverdier nettleseren sender tilbake etter lasting/språkbytte) kan
// ikke gjenskapes med Streamlit AppTest.
'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');
const { defineConfig, devices } = require('@playwright/test');
const { resolveStreamlitPythonCommand } = require('./tests/playwright_streamlit/streamlit_runtime');

const PORT = 8531;
// Ny, unik mappe per kjøring -- ALDRI recipes/. Config lastes på nytt i hver
// worker; de arver miljøvariabelen og må derfor ikke lage en egen mappe.
if (!process.env.KBH_E2E_RECIPES_DIR) {
  process.env.KBH_E2E_RECIPES_DIR = fs.mkdtempSync(path.join(os.tmpdir(), 'kbh-e2e-process-profile-'));
}
const RECIPES_DIR = process.env.KBH_E2E_RECIPES_DIR;

module.exports = defineConfig({
  testDir: './tests/playwright_streamlit',
  testMatch: '**/process-profile-persistence.spec.js',
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  timeout: 90_000,
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  webServer: {
    command:
      `${resolveStreamlitPythonCommand()} -m streamlit run app.py ` +
      `--server.headless true --server.port ${PORT} --server.address 127.0.0.1 ` +
      '--browser.gatherUsageStats false',
    url: `http://127.0.0.1:${PORT}/`,
    env: { KVERNHAUG_RECIPES_DIR: RECIPES_DIR, DEMO_MODE: '' },
    // Aldri gjenbruk en kjørende app: den kan peke på ekte oppskrifter.
    reuseExistingServer: false,
    timeout: 90_000,
  },
  projects: [
    { name: 'chromium-desktop', use: { ...devices['Desktop Chrome'], viewport: { width: 1400, height: 1000 } } },
    { name: 'firefox-desktop', use: { ...devices['Desktop Firefox'], viewport: { width: 1400, height: 1000 } } },
  ],
});
