// Browser tests share dependency selection while keeping their own contexts and cases.
import { createRequire } from 'node:module';
import { dirname, isAbsolute } from 'node:path';

function selected(name) {
  const value = process.env[name];
  if (!value || !isAbsolute(value)) throw new Error(name + ' must be a registered absolute path');
  return value;
}

export async function launchBrowser(options = {}) {
  const packageFile = selected('BUILDFLOW_PLAYWRIGHT_PACKAGE');
  const executablePath = selected('BUILDFLOW_CHROMIUM');
  const { chromium } = createRequire(import.meta.url)(dirname(packageFile));
  return chromium.launch({ headless: true, ...options, executablePath,
    env: { ...process.env, ...(options.env || {}) } });
}

export async function closeBrowser(browser) {
  if (browser?.isConnected()) await browser.close();
}

export async function withBrowser(options, check) {
  const browser = await launchBrowser(options);
  try { return await check(browser); }
  finally { await closeBrowser(browser); }
}
