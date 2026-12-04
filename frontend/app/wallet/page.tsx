import { Wallet } from '@/components/wallet';
import { redirect } from 'next/navigation';
import { paymentReceiptHref, receiptTarget } from '@/lib/payment-receipt';
import { privateMetadata } from '@/lib/seo';
export const metadata = privateMetadata('/wallet');
export default async function WalletPage({ searchParams }: {
  searchParams: Promise<{ topup?: string | string[] }>;
}) {
  const { topup } = await searchParams;
  const legacyReceipt = receiptTarget({ topup });
  if (legacyReceipt) redirect(paymentReceiptHref(legacyReceipt));
  return <Wallet />;
}
