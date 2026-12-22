// Behaviour checks of the simulator web shell, on the simulators started by design/sims.sh.
//   node design/shell-check.mjs
// Per app, at 390x844 over (simulated) HTTP: Enter on the help summary must open it and send
// nothing to the device; top/height of the file picker, status and Files link; and what the
// status says 7 s after the backend stops answering. Device input is intercepted.
import { createRequire } from 'node:module';
const { chromium } = createRequire('/usr/lib/node_modules/')('playwright');
const browser = await chromium.launch();
const apps = ['seedsigner', 'kern', 'passport', 'krux', 'jadeplus', 'goldfish', 'specter'];
await Promise.all(apps.map(async (app, i) => {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
  await ctx.addInitScript(() => Object.defineProperty(window, 'isSecureContext', { value: false }));
  const page = await ctx.newPage();
  const sent = [];
  await page.route('**/api/{button,touch}', r => { sent.push(r.request().postData()); r.fulfill({ body: '{}' }); });
  await page.goto(`http://localhost:1870${i + 1}/`, { waitUntil: 'load' });
  await page.waitForTimeout(1500);
  const boxes = await page.evaluate(() => ['#file', '#status', 'header a'].map(s => {
    const r = document.querySelector(s).getBoundingClientRect();
    return `${s} y=${Math.round(r.top)} h=${Math.round(r.height)}`;
  }));
  await page.focus('details.howto summary');
  await page.keyboard.press('Enter');
  const opened = await page.evaluate(() => document.querySelector('details.howto').open);
  const leaked = [...sent];
  await page.route('**/api/**', r => r.abort());
  await page.route('**/frame*', r => r.abort());
  await page.waitForTimeout(7000);
  console.log(`${app}: ${boxes.join(' | ')} | enter-opens-help=${opened} leaked=${JSON.stringify(leaked)}`
    + ` | offline="${(await page.textContent('#status')).trim()}"`);
}));
await browser.close();
