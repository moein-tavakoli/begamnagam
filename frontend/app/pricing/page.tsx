import { PackageCatalog } from '@/components/package-catalog';
import { StructuredData } from '@/components/structured-data';
import { pageJsonLd, publicMetadata } from '@/lib/seo';
import styles from '@/components/credit-shop.module.css';

export const metadata = publicMetadata('/pricing');
export default function PricingPage() {
  return <div className={`wrap ${styles.page}`}>
    <StructuredData data={pageJsonLd('/pricing')}/>
    <h1 className={styles.pricingTitle}>تعرفه‌های پیام</h1>
    <PackageCatalog/>
  </div>;
}
