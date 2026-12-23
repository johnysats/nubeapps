// Behaviour checks of the simulator web shell, on the simulators started by design/sims.sh.
//   node design/shell-check.mjs        (exit 1 if any check fails or a page is down)
// Per app, at 390x844 over (simulated) HTTP: who gets each key (page control or device);
// the file picker above
// the device's screen, both whole without scrolling at 390x664 (and the signed PSBT
// notice between them), and the status next to the picker, in ES and EN; the Files link no taller than the header at 390 and
// 360 px, in ES and EN; picker and Refresh equally tall, here and at 1280 px; the seed warning and the three steps (seed, PSBT, signed)
// visible outside the help and no <placeholder> in the
// text, in ES and EN; top/height of picker, status and Files link (informative); and the offline
// notice shows after losing the backend and goes away without a reload. The picker always shows
// what the camera has, and a file the camera cannot show, or a choice that fails, says so. On the six apps
// that leave the signed PSBT in a file, one put in the folder shows up with a button that downloads
// exactly that file, and no other file can be downloaded that way.
// On a second page at 1280 px, in ES and EN and with everything hidden shown: every control in
// Chromium's accessibility tree has a name that is more than symbols, there is one h1 and one main,
// headings skip no level, and the live regions are not rewritten while nothing changes.
// NAMES=1 also prints the names.
// Device and camera requests are intercepted.
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
const { chromium } = createRequire('/usr/lib/node_modules/')('playwright');
const browser = await chromium.launch();
const apps = ['seedsigner', 'kern', 'passport', 'krux', 'jadeplus', 'goldfish', 'specter'];
// The device keys of the apps with a keyboard: a button whose key is not the one Enter maps to,
// what ArrowDown sends, and whether a key is held down until released (krux and jade send one
// tap per press). The other three are touch only.
const keyboards = {
  seedsigner: { button: 'KEY1', arrow: 'KEY_DOWN', holds: true }, passport: { button: 'x', arrow: 'd', holds: true },
  krux: { button: 'PAGE', arrow: 'PAGE' }, jadeplus: { button: 'prev', arrow: 'next' },
};

// The shared folder of the apps that leave the signed PSBT in a file (Jade only shows it as a QR).
const folders = {
  seedsigner: '/data/MicroSD', kern: '/data/sdcard', passport: '/data/work/microsd',
  krux: '/data/sd', goldfish: '/data/files', specter: '/data/sd',
};

// The picker and its Refresh button read as one control.
async function sameHeight(page, expect, where) {
  const [picker, refresh] = await page.evaluate(() => ['#file', '#refresh'].map(s => document.querySelector(s).getBoundingClientRect().height));
  expect(`${where} picker and Refresh heights`, refresh, picker);
}

// What a screen reader gets, and what it would hear again on every refresh.
async function a11y(app, i, expect) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  await ctx.addInitScript(() => Object.defineProperty(window, 'isSecureContext', { value: false }));
  const page = await ctx.newPage();
  // Fill the notices that are empty until something is signed, so their rewrites show too.
  const notices = { goldfish: { readout: { status: 'a', saved: 'a.psbt', busy: false } } };
  await page.route('**/api/state', async r => {
    const response = await r.fetch();
    await r.fulfill({ response, json: { ...await response.json(), ...(folders[app] && { signed: 'a-signed.psbt' }), ...notices[app] } });
  });
  await page.goto(`http://localhost:1870${i + 1}/`, { waitUntil: 'load' });
  await page.waitForTimeout(1500);
  // The page refreshes every 5 s: a write of the same text is announced again.
  const rewritten = await page.evaluate(() => new Promise(resolve => {
    const same = new Set();
    for (const id of ['status', 'readout-status', 'signed-name']) {
      const el = document.getElementById(id);
      if (!el) continue;
      let last = el.textContent;
      new MutationObserver(() => {
        if (el.textContent === last) same.add(id);
        last = el.textContent;
      }).observe(el, { childList: true, characterData: true, subtree: true });
    }
    setTimeout(() => resolve([...same]), 6000);
  }));
  expect('live regions rewritten with the same text', rewritten, []);
  await sameHeight(page, expect, '1280px');
  // The picker goes above the device on a narrow window, and back to its place in the panel.
  const parent = () => page.evaluate(() => [document.querySelector('#picker').parentElement.className, document.querySelector('#picker').previousElementSibling?.className]);
  expect('1280px picker in the panel', await parent(), ['panel', 'row source']);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(200);
  // The first child of <main>, which has no class.
  expect('narrowed picker out of the panel', await parent(), ['', null]);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.waitForTimeout(200);
  expect('widened picker back in the panel', await parent(), ['panel', 'row source']);
  const cdp = await ctx.newCDPSession(page);
  for (const lang of ['es', 'en']) {
    await page.click(`[data-lang="${lang}"]`);
    await page.evaluate(() => {
      document.querySelectorAll('[hidden]').forEach(el => el.removeAttribute('hidden'));
      document.querySelectorAll('details').forEach(el => { el.open = true; });
    });
    const nodes = (await cdp.send('Accessibility.getFullAXTree')).nodes.filter(n => !n.ignored);
    const role = n => n.role?.value;
    const controls = nodes.filter(n => ['button', 'link', 'combobox', 'DisclosureTriangle'].includes(role(n)))
      .map(n => `${role(n)} "${(n.name?.value ?? '').trim()}"`);
    expect(`${lang} controls without a name`, controls.filter(c => !/"[^]*[\p{L}\p{N}][^]*"/u.test(c)), []);
    const levels = nodes.filter(n => role(n) === 'heading').map(n => n.properties.find(p => p.name === 'level').value.value);
    expect(`${lang} h1 count`, levels.filter(l => l === 1).length, 1);
    expect(`${lang} heading levels in order`, levels.every((l, n) => l <= (levels[n - 1] ?? 0) + 1), true);
    expect(`${lang} main count`, nodes.filter(n => role(n) === 'main').length, 1);
    const statuses = nodes.filter(n => role(n) === 'status').length;
    const want = { jadeplus: 2, goldfish: 4 }[app] ?? 3;  // #status, #offline, the signed PSBT and goldfish's reader
    expect(`${lang} live regions`, statuses, want);
    if (process.env.NAMES) console.log(`${app} ${lang}: ${controls.join(', ')}`);
  }
  await ctx.close();
}

// The picker must never name a file the camera does not have, on a page with mocked answers.
async function picker(app, i, expect) {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
  const page = await ctx.newPage();
  page.on('pageerror', e => expect('page error', e.message, null));
  let mock = {};
  let fail = false;
  const answer = async r => {
    if (fail && r.request().method() === 'POST') return r.abort();
    const response = await r.fetch({ url: `http://localhost:1870${i + 1}/api/state`, method: 'GET' });
    await r.fulfill({ response, json: { ...await response.json(), files: ['a.psbt', 'b.psbt'], connected: true, ...mock } });
  };
  await page.route('**/api/state', answer);
  await page.route('**/api/camera', answer);
  const show = async (selected, problem = null) => {
    mock = { selected, resolved: selected || null, problem, scene: '' };
    await page.click('#refresh');
    await page.waitForTimeout(500);
    return page.evaluate(() => ({ picker: document.querySelector('#file').value, status: document.querySelector('#status').innerText }));
  };
  await page.goto(`http://localhost:1870${i + 1}/`, { waitUntil: 'load' });
  await show('');
  for (const lang of ['es', 'en']) {
    await page.click(`[data-lang="${lang}"]`);
    const good = await show('a.psbt');
    expect(`${lang} picker with a file`, good.picker, 'a.psbt');
    expect(`${lang} status names the good file`, /: a\.psbt$|: a\.psbt ·/.test(good.status), true);
    const texts = [];
    for (const problem of ['missing', 'readme', 'empty', 'psbt', 'binary', 'long']) {
      const { status } = await show('a.psbt', problem);
      texts.push(status);
      expect(`${lang} status with ${problem} (${status})`, status.startsWith('⚠️ a.psbt: ') && status.length > 25, true);
    }
    expect(`${lang} distinct problem texts`, new Set(texts).size, 6);
    // Another tab, or a restart, left the camera without a file.
    expect(`${lang} picker once the camera has none`, (await show('')).picker, '');
    fail = true;
    await page.selectOption('#file', 'b.psbt');
    await page.waitForTimeout(500);
    const failed = await page.evaluate(() => ({ picker: document.querySelector('#file').value, status: document.querySelector('#status').innerText }));
    expect(`${lang} after a choice that failed`, failed, { picker: '', status: { es: 'No se pudo cambiar el archivo: probá de nuevo.', en: "Couldn't change the file: try again." }[lang] });
    fail = false;
  }
  await ctx.close();
}

async function check(app, i) {
  const failed = [];
  const expect = (name, got, want) => {
    if (JSON.stringify(got) !== JSON.stringify(want)) failed.push(`${name}: ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`);
  };
  // Runs alongside: it spends 6 s watching the page.
  const screenReader = a11y(app, i, expect).catch(e => failed.push(`a11y: ${e.message.split('\n')[0]}`));
  const pickerCheck = picker(app, i, expect).catch(e => failed.push(`picker: ${e.message.split('\n')[0]}`));
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
  await ctx.addInitScript(() => Object.defineProperty(window, 'isSecureContext', { value: false }));
  const page = await ctx.newPage();
  let sent = [];
  await page.route('**/api/{button,touch}', r => { sent.push(r.request().postData()); r.fulfill({ body: '{}' }); });
  await page.route('**/api/camera', r => r.request().method() === 'POST' ? r.fulfill({ body: '{}' }) : r.continue());
  await page.goto(`http://localhost:1870${i + 1}/`, { waitUntil: 'load' });
  await page.waitForTimeout(1500);
  // On the phone the picker is above the device, and both fit without scrolling.
  const layout = () => page.evaluate(() => {
    scrollTo(0, 0);
    const box = s => document.querySelector(s).getBoundingClientRect();
    const picker = document.querySelector('#file'), screen = document.querySelector('#device, #screen');
    return { top: Math.round(box('#file').top), status: Math.round(box('#status').top - box('#file-row').bottom),
      bottom: Math.round(screen.getBoundingClientRect().bottom), above: box('#status').bottom <= screen.getBoundingClientRect().top,
      first: Boolean(picker.compareDocumentPosition(screen) & Node.DOCUMENT_POSITION_FOLLOWING) };
  });
  const near = async lang => {
    // A link that wraps to two lines gets taller than the bar it lives in.
    for (const width of [360, 390]) {
      await page.setViewportSize({ width, height: 844 });
      const [link, bar] = await page.evaluate(() => ['header a', 'header'].map(s => Math.round(document.querySelector(s).getBoundingClientRect().height)));
      expect(`${lang} ${width}px Files link ${link}px fits the ${bar}px header`, link <= bar, true);
    }
    await page.setViewportSize({ width: 390, height: 664 });
    const { top, status, bottom, above, first } = await layout();
    expect(`${lang} picker at ${top}px and device screen down to ${bottom}px fit in 390x664`, top >= 0 && bottom <= 664, true);
    expect(`${lang} picker above the screen, and before it in the focus order`, [above, first], [true, true]);
    expect(`${lang} picker to status ${status}px is under 40`, status < 40, true);
    await page.setViewportSize({ width: 390, height: 844 });
    return `${lang} picker=${top} screen-bottom=${bottom} status=+${status}`;
  };
  // The warning and the three steps show without opening anything, and no text has a <placeholder> in it.
  const warnings = {
    es: '⚠️ Es un simulador para aprender y probar: nunca uses una seed que tenga fondos.',
    en: '⚠️ This is a simulator for learning and testing: never use a seed that holds funds.',
  };
  const notes = async lang => {
    const got = await page.evaluate(() => {
      const el = document.querySelector('#sim-warning');
      return { warning: el && !el.closest('details') && el.checkVisibility() ? el.innerText : null,
        steps: [...document.querySelectorAll('ol.steps > li')].filter(li => !li.closest('details') && li.checkVisibility()).map(li => li.querySelector('b').innerText),
        sample: Boolean(document.querySelector('ol.steps > li')?.innerText.includes('ejemplo-seed-publica.txt')),
        placeholders: document.querySelector('main').textContent.match(/<(nombre|name|huella|fingerprint)>/g) };
    });
    expect(`${lang} warning, steps and placeholders`, got, { warning: warnings[lang],
      steps: ['Seed', 'PSBT', { es: 'PSBT firmado', en: 'Signed PSBT' }[lang]], sample: true, placeholders: null });
  };
  await notes('es');
  await sameHeight(page, expect, 'touch');
  const gaps = [await near('es')];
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

  expect('starts in', await page.getAttribute('html', 'lang'), 'es');
  await page.focus('[data-lang="en"]');
  expect('Space on EN leaks', await presses(() => page.keyboard.press('Space')), []);
  expect('Space on EN switches', await page.getAttribute('html', 'lang'), 'en');
  await notes('en');
  gaps.push(await near('en'));

  // Two known options, so the check does not depend on what the shared folder holds.
  await page.evaluate(() => {
    const file = document.querySelector('#file');
    // Read on change: choosing makes the page reload the real list.
    file.addEventListener('change', () => { window.picked = file.value; });
    file.replaceChildren(new Option('a', 'a'), new Option('b', 'b'));
    file.focus();
  });
  expect('ArrowDown on the file picker leaks', await presses(() => page.keyboard.press('ArrowDown')), []);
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
    if (keys.holds) {
      const arrow = action => sent.filter(b => b.includes(`action=${action}`)).map(b => new URLSearchParams(b).get('key'));
      // A key pressed on the body and released with the focus elsewhere must still be released.
      await blur();
      sent = [];
      await page.keyboard.down('ArrowDown');
      await page.focus('#file');
      await page.keyboard.up('ArrowDown');
      await page.waitForTimeout(700);
      expect('key pressed before moving the focus', arrow('down'), [keys.arrow]);
      expect('key released after moving the focus', arrow('up'), [keys.arrow]);
      // Released outside the tab: its keyup never arrives, and the next Space is the page's.
      await blur();
      await page.keyboard.down('Space');
      await page.evaluate(() => dispatchEvent(new Event('blur')));
      await page.focus('[data-lang="es"]');
      await page.keyboard.press('Space');
      expect('Space on ES after losing the window', await page.getAttribute('html', 'lang'), 'es');
    }
  }

  const offline = () => page.locator('#offline').innerText({ timeout: 2000 });
  expect('offline notice while online', await offline(), '');
  const cut = ['**/api/**', '**/frame*'];
  for (const url of cut) await page.route(url, r => r.abort());
  // A frame already in flight can still land up to 1.5 s after the cut, hence the extra second.
  await page.waitForTimeout(6000);
  const notice = await offline();
  expect('offline notice after losing the backend', notice !== '', true);
  for (const url of cut) await page.unroute(url);
  await page.waitForTimeout(3000);
  expect('offline notice once it is back', await offline(), '');
  // Every app that leaves the signed PSBT in a file has to offer it, with a button that downloads it.
  if (folders[app]) {
    const name = `${'billetera-de-ahorros-'.repeat(4)}signed.psbt`;
    // The smallest PSBT there is: an unsigned-transaction key and an empty input map.
    const psbt = Buffer.from('70736274ff01000107000000', 'hex');
    execFileSync('docker', ['exec', '-i', `uxa-${app}`, 'sh', '-c', `cat > '${folders[app]}/${name}'`], { input: psbt });
    await page.evaluate(() => localStorage.setItem('nubeapps-lang', 'es'));
    await page.reload({ waitUntil: 'load' });
    for (const [lang, title, button] of [['es', '✓ PSBT firmado', 'Descargar'], ['en', '✓ Signed PSBT', 'Download']]) {
      await page.click(`[data-lang="${lang}"]`);
      await page.waitForTimeout(500);
      const got = await page.evaluate(() => {
        const link = document.querySelector('#signed-download');
        const label = document.querySelector('#signed-name');
        return { title: document.querySelector('#signed b').innerText, name: label.checkVisibility() && label.innerText,
          button: link.innerText, big: parseFloat(getComputedStyle(label).fontSize) >= 15 && link.getBoundingClientRect().height >= 44,
          fits: document.documentElement.scrollWidth <= document.documentElement.clientWidth };
      });
      expect(`${lang} signed PSBT`, got, { title, name, button, big: true, fits: true });
      const [download] = await Promise.all([page.waitForEvent('download', { timeout: 5000 }), page.click('#signed-download')]);
      await near(lang);
      await page.setViewportSize({ width: 390, height: 664 });
      const card = await page.evaluate(() => {
        scrollTo(0, 0);
        const box = s => document.querySelector(s).getBoundingClientRect();
        return [box('#status').bottom <= box('#signed').top, box('#signed').bottom <= box('#device, #screen').top];
      });
      expect(`${lang} signed PSBT between the picker and the screen at 390x664`, card, [true, true]);
      await page.setViewportSize({ width: 390, height: 844 });
      expect(`${lang} downloaded name`, download.suggestedFilename(), name);
      expect(`${lang} downloaded bytes`, readFileSync(await download.path()).equals(psbt), true);
    }
    for (const other of ['ejemplo-seed-publica.txt', '../' + name, '']) {
      const response = await page.request.get(`http://localhost:1870${i + 1}/api/signed?file=${encodeURIComponent(other)}`);
      expect(`download of "${other}"`, response.status(), 404);
    }
    execFileSync('docker', ['exec', `uxa-${app}`, 'rm', `${folders[app]}/${name}`]);
  }
  await screenReader;
  await pickerCheck;
  console.log(`${app}: ${boxes.join(' | ')} | enter-opens-help=${opened} leaked=${JSON.stringify(leaked)}`
    + ` | ${gaps.join(' ')}`
    + ` | offline="${notice}"` + failed.map(f => `\n  FAIL ${f}`).join(''));
  if (failed.length) process.exitCode = 1;
}

await Promise.all(apps.map((app, i) => check(app, i).catch(e => {
  console.log(`${app}: FAIL ${e.message.split('\n')[0]}`);
  process.exitCode = 1;
})));
await browser.close();
