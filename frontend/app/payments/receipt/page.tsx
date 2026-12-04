import { PaymentReceipt } from '@/components/payment-receipt';
import { receiptTarget } from '@/lib/payment-receipt';
import { privateMetadata } from '@/lib/seo';

export const metadata = privateMetadata('/payments/receipt');

export default async function Page({ searchParams }: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  return <PaymentReceipt target={receiptTarget(await searchParams)} />;
}
