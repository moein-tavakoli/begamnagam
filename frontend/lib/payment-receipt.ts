const receiptKinds = ['purchase', 'topup', 'order'] as const;
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;

export type ReceiptKind = typeof receiptKinds[number];
export type ReceiptTarget = { kind: ReceiptKind; id: string };

export function receiptTarget(query: Record<string, string | string[] | undefined>): ReceiptTarget | null {
  const kinds = receiptKinds.filter(kind => query[kind] !== undefined);
  if (kinds.length !== 1) return null;
  const kind = kinds[0];
  const id = query[kind];
  return typeof id === 'string' && uuid.test(id) ? { kind, id } : null;
}

export function paymentReceiptHref({ kind, id }: ReceiptTarget) {
  return `/payments/receipt?${new URLSearchParams({ [kind]: id })}`;
}

export function receiptOutcome(kind: ReceiptKind, status: string) {
  if (status === 'credited' || (kind === 'order' && ['verified', 'legacy_demo_paid'].includes(status))) return 'success';
  if (['wallet_returned', 'refunded'].includes(status)) return 'returned';
  if (['failed', 'rejected', 'cancelled'].includes(status)) return 'failure';
  return 'pending';
}
