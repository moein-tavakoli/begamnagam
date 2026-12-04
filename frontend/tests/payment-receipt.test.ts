import assert from 'node:assert/strict';
import test from 'node:test';
import { paymentReceiptHref, receiptOutcome, receiptTarget } from '../lib/payment-receipt.ts';

const id = '4bcc5714-3791-46c4-8595-d574fe953e88';

test('only one canonical receipt ID is accepted and bank callback flags do not set the result', () => {
  assert.deepEqual(receiptTarget({ purchase: id, status: 'success' }), { kind: 'purchase', id });
  assert.equal(receiptTarget({ purchase: id, topup: id }), null);
  assert.equal(receiptTarget({ purchase: [id, id] }), null);
  assert.equal(receiptTarget({ topup: '/api/v1/manage/session' }), null);
  assert.equal(paymentReceiptHref({ kind: 'topup', id }), `/payments/receipt?topup=${id}`);
});

test('package and wallet receipts succeed only once the credit is posted', () => {
  assert.equal(receiptOutcome('purchase', 'credited'), 'success');
  assert.equal(receiptOutcome('topup', 'credited'), 'success');
  assert.equal(receiptOutcome('purchase', 'verified'), 'pending');
  assert.equal(receiptOutcome('purchase', 'unknown'), 'pending');
  assert.equal(receiptOutcome('purchase', 'failed'), 'failure');
  assert.equal(receiptOutcome('purchase', 'wallet_returned'), 'returned');
  assert.equal(receiptOutcome('order', 'verified'), 'success');
});
