// Run with the isolated Next frontend and a local Playwright installation.
const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const origin = new URL(process.env.BASE_URL || 'http://127.0.0.1:3187');
assert.ok(['127.0.0.1', 'localhost'].includes(origin.hostname));
const purchaseId = 'c2245452-da8c-492c-9308-436f09b9e8a4';
const giftId = '4902c0f1-a84d-4c85-b83d-e69065072fe5';
const giftPackage = { id: 21, gift_only: true, name: 'بستهٔ هدیهٔ ۳ پیامی', message_count: 3, price_toman: 15000, revision: 0 };
const apiPrefix = '/api/v1';

async function exercise(browser, width, recipient) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, reducedMotion: 'reduce', serviceWorkers: 'block' });
  try {
    let accepted = false;
    const buys = [];
    const errors = [];
    const page = await context.newPage();
    page.on('pageerror', err => errors.push(err.message));
    await context.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin.origin) return route.abort();
      const path = url.pathname;
      const payment = { id: purchaseId, name: giftPackage.name, amount_toman: 15000, message_count: 3,
        status: 'credited', payment_method: 'wallet', gift: { id: giftId, status: 'ready' } };
      if (path === apiPrefix + '/bootstrap') return route.fulfill({ json: {
        authenticated: true, session_identity: 'package-gift-fixture', demo_mode: true, payment_backend: 'demo',
        payment_options: { wallet_enabled: true, gateway_enabled: false, wallet_terms_version: 'fixture' },
        prepared_gifts_only: true, prepared_gifts_remaining: 1, purchased_sends_remaining: accepted ? 3 : 0,
        categories: [], rewrite_mode: 'gapgpt',
      } });
      if (path === apiPrefix + '/package-gifts' && request.method() === 'GET') return route.fulfill({ json: {
        packages: [giftPackage], sent: [], received: recipient ? [{
          id: giftId, name: giftPackage.name, sender_name: 'سارا', message_count: 3, status: accepted ? 'accepted' : 'ready', reply_url: null,
        }] : [],
      } });
      if (path === apiPrefix + '/package-gifts') {
        buys.push({ key: request.headers()['idempotency-key'], body: request.postDataJSON() });
        if (buys.length === 1) return route.abort();
        return route.fulfill({ json: { id: giftId, purchase_id: purchaseId, status: 'ready', payment } });
      }
      if (path === `${apiPrefix}/package-gifts/${giftId}/accept`) {
        assert.equal(recipient, true);
        accepted = true;
        return route.fulfill({ json: { id: giftId, name: giftPackage.name, sender_name: 'سارا',
          message_count: 3, status: 'accepted', reply_url: '/send#' + giftId.replaceAll('-', '') } });
      }
      if (path === apiPrefix + '/personal-share/resolve') {
        assert.equal(accepted, true);
        return route.fulfill({ json: { recipient_masked: 'فرستندهٔ هدیه', kind: 'gift' } });
      }
      if (path === apiPrefix + '/credit-purchases/' + purchaseId) return route.fulfill({ json: payment });
      if (path === apiPrefix + '/orders') throw new Error('Viewing or accepting a gift must never send a message');
      if (path.startsWith(apiPrefix)) return route.fulfill({ json: {} });
      return route.continue();
    });

    await page.goto(new URL('/gifts', origin).href);
    if (recipient) {
      await page.getByText('سارا · ۳ پیام', { exact: true }).waitFor();
      assert.equal(await page.getByRole('link', { name: 'پیام به فرستندهٔ هدیه' }).count(), 0);
      await page.getByRole('button', { name: 'پذیرش هدیه' }).click();
      await page.getByText('۳ اعتبار به حسابت اضافه شد.').waitFor();
      await page.getByRole('link', { name: 'پیام به فرستندهٔ هدیه' }).click();
      await page.getByText('پیام به فرستندهٔ هدیه', { exact: true }).waitFor();
      assert.equal(await page.locator('#quote-recipient').count(), 0);
    } else {
      await page.getByLabel('شمارهٔ موبایل گیرنده').fill('۰۹۹۰۱۲۳۴۵۶۱');
      await page.getByLabel('نام نمایشی برای گیرنده (اختیاری)').fill('سارا');
      await page.getByLabel('روش پرداخت').selectOption('wallet');
      await page.getByRole('checkbox', { name: /شرایط و اعتبار/ }).check();
      const button = page.getByRole('button', { name: /خرید هدیه · ۱۵[٬,]۰۰۰/ });
      await button.click();
      await page.getByRole('alert').filter({ hasText: 'ارتباط با سرویس برقرار نشد' }).waitFor();
      await button.click();
      await page.getByText('پرداخت هدیه ثبت شد.', { exact: true }).waitFor();
      assert.equal(buys.length, 2);
      assert.ok(buys[0].key);
      assert.deepEqual(buys[0], buys[1]);
      assert.deepEqual(buys[0].body, {
        package_id: 21, package_revision: 0, recipient_phone: '09901234561', sender_name: 'سارا',
        allow_reply: true, payment_method: 'wallet', wallet_consent: true, wallet_terms_version: 'fixture',
      });
    }
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ width, flow: recipient ? 'claim and reply' : 'buy and retry', passed: true }));
  } finally { await context.close(); }
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROME });
  try {
    for (const width of [1440, 375]) for (const recipient of [false, true]) await exercise(browser, width, recipient);
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
