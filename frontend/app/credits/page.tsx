import { redirect } from 'next/navigation';
import { CreditPackages } from "@/components/credit-packages";
import { paymentReceiptHref, receiptTarget } from '@/lib/payment-receipt';
import { privateMetadata } from "@/lib/seo";

export const metadata = privateMetadata("/credits");

export default async function Page({ searchParams }: {
  searchParams: Promise<{ purchase?: string | string[]; package?: string | string[] }>;
}) {
  const query = await searchParams;
  const legacyReceipt = receiptTarget({ purchase: query.purchase });
  if (legacyReceipt) redirect(paymentReceiptHref(legacyReceipt));
  const requested = typeof query.package === 'string' && /^[1-9][0-9]*$/.test(query.package) ? Number(query.package) : null;
  const packageId = Number.isSafeInteger(requested) ? requested : null;
  return <div className="account-page wrap"><div className="account-heading"><h1>{packageId ? 'پرداخت بسته' : 'اعتبار پیام‌های من'}</h1></div><CreditPackages packageId={packageId}/></div>;
}
