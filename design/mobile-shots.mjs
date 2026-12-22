// Screenshots at 390/360px + horizontal overflow + touch targets under 44px.
// Runs against the real simulators started by design/sims.sh (no API mocks); Playwright is global.
//   OUT=/tmp/shots/kern BASE=http://localhost:18702 node design/mobile-shots.mjs
// Env: BASE, OUT (required), PAGES (default /), STORAGE (JSON of localStorage), CLICK (selector).
// It waits for `load`, never `networkidle`: the page long-polls its screen and is never idle.
import { createRequire } from 'node:module';
const { chromium, devices } = createRequire('/usr/lib/node_modules/')('playwright');

const BASE = process.env.BASE || 'http://localhost:4173';
const OUT = process.env.OUT;
if (!OUT) { console.error('OUT is required'); process.exit(1); }
const pages = (process.env.PAGES || '/').split(',');
const storage = JSON.parse(process.env.STORAGE || '{}');
let mocks = () => false;
try { mocks = (await import(new URL('./mocks.mjs', import.meta.url))).default; } catch (e) { if (e.code !== 'ERR_MODULE_NOT_FOUND') throw e; }

const browser = await chromium.launch();
for (const [name, vp] of [['iphone13', devices['iPhone 13']], ['android360', { ...devices['Galaxy S9+'], viewport: { width: 360, height: 740 } }]]) {
  const ctx = await browser.newContext({ ...vp });
  await ctx.addInitScript(entries => { for (const [k, v] of Object.entries(entries)) localStorage.setItem(k, v); }, storage);
  const page = await ctx.newPage();
  for (const p of pages) {
    await page.goto(BASE + p, { waitUntil: 'load' });
    await page.waitForTimeout(1500);
    if (process.env.CLICK) { await page.click(process.env.CLICK); await page.waitForTimeout(400); }
    const m = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth,
      wide: [...document.querySelectorAll('body *')].filter(e => e.getBoundingClientRect().right > document.documentElement.clientWidth + 1).slice(0, 8).map(e => e.tagName + '.' + e.className + ' r=' + Math.round(e.getBoundingClientRect().right)) }));
    console.log(name, p, JSON.stringify(m));
    const small = await page.evaluate(() => [...document.querySelectorAll('button, a[href], input, select, textarea, [role="button"], [role="tab"]')]
      .filter(e => e.offsetParent !== null && !['hidden', 'checkbox', 'radio'].includes(e.type))
      .map(e => {
        const r = e.getBoundingClientRect(), a = getComputedStyle(e, '::after');
        const hit = a.content !== 'none' && a.position === 'absolute';
        return { t: e.tagName.toLowerCase() + (e.className && typeof e.className === 'string' ? '.' + e.className.split(' ').slice(0, 3).join('.') : ''), txt: (e.innerText || e.getAttribute('aria-label') || '').trim().slice(0, 20),
          w: Math.round(Math.max(r.width, hit ? parseFloat(a.width) || 0 : 0)), h: Math.round(Math.max(r.height, hit ? parseFloat(a.height) || 0 : 0)) };
      })
      .filter(s => s.w < 44 || s.h < 44));
    if (small.length) console.log('  small targets:', JSON.stringify(small));
    const slug = p.replace(/\W+/g, '_') || 'root';
    await page.screenshot({ path: `${OUT}/${name}${slug}.png` });
    await page.screenshot({ path: `${OUT}/${name}${slug}_full.png`, fullPage: true });
  }
  await ctx.close();
}
await browser.close();
