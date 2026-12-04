"use client";

import Link from 'next/link';
import { useApp } from './app-provider';
import { Icon } from './icons';
import { ServiceState } from './feedback';
import { ConversionExposure } from './conversion-exposure';
import { creditCheckoutHref, creditPaymentMethods } from '@/lib/credit-purchases';
import { useCheckoutPreviewId } from '@/lib/use-checkout-preview-id';
import { perMessagePrice, toman } from '@/lib/format';
import { exhaustedFunnelSession, useFunnelVisibility, useProductFunnel } from '@/lib/product-funnel';
import styles from './credit-shop.module.css';

const fa = new Intl.NumberFormat('fa-IR');
export function PackageCatalog() {
  const { data } = useApp();
  const previewId = useCheckoutPreviewId();
  const paymentStatus = creditPaymentMethods(data).status;
  const paymentClosed = paymentStatus === 'closed';
  const session = exhaustedFunnelSession(data);
  const record = useProductFunnel(session);
  const offerDetail = paymentClosed ? 'pricing_closed' : 'pricing_open';
  const firstOffer = useFunnelVisibility<HTMLAnchorElement>(!!session && paymentStatus !== 'unknown',
    record, 'offer_seen', offerDetail);
  const packages = (data?.message_packages ?? []).filter(item => item.active);
  return <section className={styles.catalog} aria-label="بسته‌های پیام">
    <ServiceState/>
    {paymentClosed && <p className={styles.notice} role="status">خرید بسته فعلاً غیرفعال است. می‌توانی قیمت‌ها را بررسی کنی و از هدیه‌های باقی‌مانده‌ات استفاده کنی.</p>}
    {packages.length > 0 && data?.conversion_experiment?.key === 'price' && <ConversionExposure surface="pricing" />}
    <div className={styles.cards}>{packages.map((item, index) => <article key={item.id} className={`${styles.package} ${styles[`color${index % 4}`]}`} style={{animationDelay:`${index*60}ms`}}>
      <div className={styles.packageTop}><span>{item.name}</span><Icon name="chat" size={23}/></div>
      <h2 className={styles.units}>{fa.format(item.message_count)} <span>پیام</span></h2>
      <p className={styles.price}>{toman(item.price_toman)}<small>قیمت کل بسته</small><small>هر پیام {perMessagePrice(item.price_toman, item.message_count)}</small></p>
      <p className={styles.packageNote}><Icon name="check" size={16}/> هر ارسال، یک اعتبار</p>
      <Link ref={index === 0 ? firstOffer : undefined} className={`button primary ${styles.paymentButton}`}
        href={creditCheckoutHref(previewId ?? '', item.id)} prefetch={false} onClick={() => {
          if (paymentStatus !== 'unknown') record('offer_seen', offerDetail);
          record('offer_clicked', 'catalog');
        }}>{paymentClosed ? 'بررسی بسته' : 'خرید بسته'} <Icon name="arrow" size={18}/></Link>
    </article>)}</div>
    {data && !packages.length && <p className={styles.empty}>فعلاً بستهٔ فعالی موجود نیست؛ کمی بعد دوباره سر بزن.</p>}
  </section>;
}
