// Behaviour checks of the simulator web shell, on the simulators started by design/sims.sh.
//   node design/shell-check.mjs        (exit 1 if a keyboard check fails or a page is down)
// Per app, at 390x844 over (simulated) HTTP: who gets each key (page control or device);
// top/height of the file picker, status and Files link; and what the status says 7 s after the
// backend stops answering (informative). Device and camera requests are intercepted.
import { createRequire } from 'node:module';
const { chromium } = createRequire('/usr/lib/node_modules/')('playwright');
const browser = await chromium.launch();
const apps = ['seedsigner', 'kern', 'passport', 'krux', 'jadeplus', 'goldfish', 'specter'];
// The device keys of the apps with a keyboard: a button whose key is not the one Enter maps to,
// and what ArrowDown sends. The other three are touch only.
const keyboards = {
  seedsigner: { button: 'KEY1', arrow: 'KEY_DOWN' }, passport: { button: 'x', arrow: 'd' },
  krux: { button: 'PAGE', arrow: 'PAGE' }, jadeplus: { button: 'prev', arrow: 'next' },
};

async function check(app, i) {
  const failed = [];
  const expect = (name, got, want) => {
    if (JSON.stringify(got) !== JSON.stringify(want)) failed.push(`${name}: ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`);
  };
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
  await ctx.addInitScript(() => Object.defineProperty(window, 'isSecureContext', { value: false }));
  const page = await ctx.newPage();
  let sent = [];
  await page.route('**/api/{button,touch}', r => { sent.push(r.request().postData()); r.fulfill({ body: '{}' }); });
  await page.route('**/api/camera', r => r.request().method() === 'POST' ? r.fulfill({ body: '{}' }) : r.continue());
  await page.goto(`http://localhost:1870${i + 1}/`, { waitUntil: 'load' });
  await page.waitForTimeout(1500);
  const boxes = await page.evaluate(() => ['#file', '#status', 'header a'].map(s => {
    const r = document.querySelector(s).getBoundingClientRect();
    return `${s} y=${Math.round(r.top)} h=${Math.round(r.height)}`;
  }));

  // What an action sends to the device: waits for the POST queue (and passport's 300 ms hold),
  // and counts presses, that is everything but the "up".
  const presses = async action => {
    sent = [];
    await action();
    await page.waitForTimeout(700);
    return sent.filter(b => !b.includes('action=up')).map(b => new URLSearchParams(b).get('key') ?? b);
  };
  const howtoOpen = () => page.evaluate(() => document.querySelector('details.howto').open);

  await page.focus('details.howto summary');
  const leaked = await presses(() => page.keyboard.press('Enter'));
  const opened = await howtoOpen();
  expect('Enter opens the help', opened, true);
  expect('Enter on the help leaks', leaked, []);

  await page.focus('[data-lang="en"]');
  expect('Space on EN leaks', await presses(() => page.keyboard.press('Space')), []);
  expect('Space on EN switches', await page.getAttribute('html', 'lang'), 'en');

  // Two known options, so the check does not depend on what the shared folder holds.
  const picked = await page.evaluate(() => {
    const file = document.querySelector('#file');
    // Read on change: choosing makes the page reload the real list.
    file.addEventListener('change', () => { window.picked = file.value; });
    file.replaceChildren(new Option('a', 'a'), new Option('b', 'b'));
    file.focus();
  }).then(() => presses(() => page.keyboard.press('ArrowDown')));
  expect('ArrowDown on the file picker leaks', picked, []);
  expect('ArrowDown on the file picker picks', await page.evaluate(() => window.picked), 'b');

  const keys = keyboards[app];
  if (keys) {
    const button = `[data-key="${keys.button}"]`;
    const blur = () => page.evaluate(() => document.activeElement.blur());
    for (const key of ['Enter', 'Space']) {
      await page.focus(button);
      expect(`${key} on a device button`, await presses(() => page.keyboard.press(key)), [keys.button]);
    }
    await blur();
    expect('ArrowDown on the body', await presses(() => page.keyboard.press('ArrowDown')), [keys.arrow]);
    expect('Ctrl+ArrowDown leaks', await presses(() => page.keyboard.press('Control+ArrowDown')), []);
    await page.click(button);
    await page.waitForTimeout(700);
    expect('ArrowDown after clicking a device button', await presses(() => page.keyboard.press('ArrowDown')), [keys.arrow]);
    // A key pressed on the body and released with the focus elsewhere must still be released.
    await blur();
    sent = [];
    await page.keyboard.down('ArrowDown');
    await page.focus('#file');
    await page.keyboard.up('ArrowDown');
    await page.waitForTimeout(700);
    const holds = sent.some(b => b.includes('action=down'));
    if (holds) expect('key released after moving the focus', sent.filter(b => b.includes('action=up')).length, 1);
  }

  await page.route('**/api/**', r => r.abort());
  await page.route('**/frame*', r => r.abort());
  await page.waitForTimeout(7000);
  console.log(`${app}: ${boxes.join(' | ')} | enter-opens-help=${opened} leaked=${JSON.stringify(leaked)}`
    + ` | offline="${(await page.textContent('#status')).trim()}"` + failed.map(f => `\n  FAIL ${f}`).join(''));
  if (failed.length) process.exitCode = 1;
}

await Promise.all(apps.map((app, i) => check(app, i).catch(e => {
  console.log(`${app}: FAIL ${e.message.split('\n')[0]}`);
  process.exitCode = 1;
})));
await browser.close();
