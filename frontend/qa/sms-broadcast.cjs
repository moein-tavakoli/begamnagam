// With an isolated Next.js dev server running, run:
// BASE_URL=http://127.0.0.1:3139 PLAYWRIGHT_MODULE=/path/to/playwright node qa/sms-broadcast.cjs
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

const origin = new URL(process.env.BASE_URL || 'http://127.0.0.1:3139');
assert.ok(['127.0.0.1', 'localhost'].includes(origin.hostname), 'Use a local development server');
const api = '/api/v1/manage/sms-broadcasts';
const groups = [
  { key: 'all', label: 'همهٔ کاربران واجد شرایط', description: 'شماره‌های تأییدشدهٔ واجد شرایط', default_message: 'سلام به همه', recipient_count: 21 },
  { key: 'no_successful_send', label: 'بدون ارسال موفق', description: 'کاربرانی که ارسال موفق نداشته‌اند', default_message: 'پیام اولت را بفرست', recipient_count: 12 },
  { key: 'no_send_request', label: 'بدون درخواست ارسال', description: 'کاربرانی که درخواست ارسال ثبت نکرده‌اند', default_message: 'یک پیام بنویس', recipient_count: 4 },
];

async function exercise(browser, width, mode) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, serviceWorkers: 'block' });
  try {
    const calls = [];
    const errors = [];
    const row = {
      id: 'opaque-batch-id', group: 'no_successful_send', mode: 'demo',
      created_at: '2026-12-04T10:00:00Z', recipient_count: 12, counts: { pending: 12 },
    };
    const recent = [];
    const page = await context.newPage();
    page.on('pageerror', error => errors.push(error.message));
    await context.route('**/*', async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin.origin) return route.abort();
      if (url.pathname === '/api/v1/manage/session') {
        return route.fulfill({ json: { authenticated: true, session_identity: 'test-sms-broadcast', permissions: ['send_admin_sms'], resources: [] } });
      }
      if (!url.pathname.startsWith('/api/')) return route.continue();
      const body = request.postDataJSON();
      calls.push({ path: url.pathname, method: request.method(), body });
      if (url.pathname === api && request.method() === 'GET') return route.fulfill({ json: { mode, groups, recent } });
      if (url.pathname === api + '/preview') {
        return route.fulfill({ json: {
          ...body, token: mode === 'disabled' ? null : `review-${calls.length}-۱`, mode, segments: 2,
          message: `بگم نگم\n${body.message}\nلغو دریافت: https://begamnagam.ir/preferences`,
          recipient_count: groups.find(group => group.key === body.group).recipient_count,
        } });
      }
      if (url.pathname === api && request.method() === 'POST' && mode === 'demo') {
        if (!recent.length) {
          recent.push(row);
          return route.abort('failed');
        }
        return route.fulfill({ json: { broadcast: row } });
      }
      return route.fulfill({ status: 501, json: { error: { code: 'unexpected', message: url.pathname } } });
    });

    await page.goto(new URL('/manage/send-sms', origin).href);
    await page.getByRole('heading', { name: 'ارسال پیام', exact: true }).waitFor();
    if (width < 900) await page.getByRole('button', { name: 'بازکردن منوی مدیریت' }).click();
    const navigation = page.getByRole('group', { name: 'پیام‌رسانی' }).getByRole('link', { name: 'ارسال پیام' });
    await navigation.waitFor();
    assert.equal(await navigation.getAttribute('aria-current'), 'page');
    if (width < 900) await page.getByRole('button', { name: 'بستن منوی مدیریت' }).click();

    const recipient = page.getByLabel('گروه گیرندگان');
    const draft = page.getByRole('textbox', { name: 'متن پیامک' });
    const preview = page.getByRole('button', { name: 'پیش‌نمایش پیامک' });
    await draft.waitFor();
    assert.equal(await draft.inputValue(), 'سلام به همه');
    await recipient.selectOption('no_send_request');
    assert.equal(await draft.inputValue(), 'یک پیام بنویس');
    await recipient.selectOption('no_successful_send');
    assert.equal(await draft.inputValue(), 'پیام اولت را بفرست');
    await draft.fill('پیش‌نویس ۱');
    await recipient.selectOption('all');
    await recipient.selectOption('no_successful_send');
    assert.equal(await draft.inputValue(), 'پیش‌نویس ۱');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);

    if (mode === 'disabled') {
      for (const group of groups) {
        await recipient.selectOption(group.key);
        const draftText = `ویرایش متن ${group.label}`;
        await draft.fill(draftText);
        await preview.click({ timeout: 5000 });
        const dialog = page.getByRole('dialog', { name: 'پیش‌نمایش پیامک' });
        await dialog.getByText(draftText, { exact: false }).waitFor();
        assert.equal(await dialog.getByRole('button', { name: /ارسال واقعی|ارسال آزمایشی به/ }).count(), 0);
        await dialog.getByRole('button', { name: 'بازگشت به ویرایش' }).click();
        await dialog.waitFor({ state: 'hidden' });
        assert.equal(await draft.inputValue(), draftText);
      }
      assert.deepEqual(calls.filter(call => call.path.endsWith('/preview')).map(call => call.body.group),
        groups.map(group => group.key));
      assert.equal(calls.some(call => call.path === api && call.method !== 'GET'), false);
      assert.deepEqual(errors, []);
      return;
    }

    await preview.click();
    const dialog = page.getByRole('dialog', { name: 'پیش‌نمایش پیامک' });
    await dialog.getByText('لغو دریافت:', { exact: false }).waitFor();
    assert.match(await dialog.innerText(), /۱۲ نفر/);
    assert.match(await dialog.innerText(), /۲ بخش پیامک/);
    assert.equal(calls.filter(call => call.path === api && call.method === 'POST').length, 0);
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'hidden' });
    await draft.fill('ویرایش ۲');
    await preview.click();
    await dialog.getByText('ویرایش 2', { exact: false }).waitFor();

    const confirm = dialog.getByRole('button', { name: 'ارسال آزمایشی به ۱۲ نفر' });
    await confirm.click();
    await dialog.getByRole('alert').waitFor();
    await dialog.getByRole('button', { name: 'تلاش دوباره برای ثبت ارسال' }).click();
    await page.getByText('درخواست ارسال آزمایشی ثبت شد.').waitFor();
    const previews = calls.filter(call => call.path.endsWith('/preview'));
    const sends = calls.filter(call => call.path === api && call.method === 'POST');
    assert.deepEqual(previews.map(call => call.body.message), ['پیش‌نویس 1', 'ویرایش 2']);
    assert.equal(sends.length, 2);
    assert.deepEqual(sends[0].body, sends[1].body);
    assert.deepEqual(sends[0].body, { group: 'no_successful_send', message: 'ویرایش 2', token: `review-${calls.indexOf(previews[1]) + 1}-۱` });
    await page.getByText('در انتظار ۱۲', { exact: true }).waitFor();
    row.counts = { delivered_demo: 12 };
    await page.getByRole('button', { name: 'به‌روزرسانی' }).click();
    await page.getByText('تحویل آزمایشی ۱۲', { exact: true }).waitFor();
    assert.deepEqual(errors, []);
  } finally {
    await context.close();
  }
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROME });
  try {
    await exercise(browser, 1440, 'demo');
    await exercise(browser, 375, 'demo');
    await exercise(browser, 1440, 'disabled');
    await exercise(browser, 375, 'disabled');
    console.log('SMS broadcast browser checks passed on desktop and mobile.');
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
