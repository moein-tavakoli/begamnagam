"use client";

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { api, ApiError, errorMessage, openPaymentGateway } from '@/lib/api';
import { exhaustedFunnelSession, useProductFunnel } from '@/lib/product-funnel';
import { creditReviewHref } from '@/lib/credit-purchases';
import { toman } from '@/lib/format';
import { receiptOutcome, type ReceiptTarget } from '@/lib/payment-receipt';
import { useApp } from './app-provider';
import { AuthGate } from './auth-gate';
import { ErrorBox, ServiceState } from './feedback';
import { Icon } from './icons';
import styles from './credit-shop.module.css';

type ReceiptData = {
  status: string;
  amount_toman: number;
  created_at?: string;
  credited_at?: string | null;
  payment_reference?: string | null;
  name?: string;
  message_count?: number;
  resume_status?: string | null;
  resume_preview_id?: string | null;
  financial_status?: string;
  paid_at?: string | null;
  redirect_url?: string | null;
  gift?: { status: 'unpaid' | 'ready' | 'accepted' };
};

const destinations = {
  purchase: { api: '/credit-purchases', account: '/credits', retry: '/pricing', label: 'خرید بستهٔ پیام' },
  topup: { api: '/wallet/topups', account: '/wallet', retry: '/wallet', label: 'شارژ کیف پول' },
  order: { api: '/orders', account: '/history', retry: '/history', label: 'پرداخت سفارش' },
};
const titles = {
  success: 'پرداخت موفق بود',
  failure: 'پرداخت موفق نبود',
  returned: 'مبلغ پرداخت برگشت داده شد',
  pending: 'پرداخت در حال بررسی است',
};
const date = new Intl.DateTimeFormat('fa-IR', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Tehran' });
const number = new Intl.NumberFormat('fa-IR');

export function PaymentReceipt({ target }: { target: ReceiptTarget | null }) {
  const { data } = useApp();
  return <div className={`wrap account-page ${styles.receiptPage}`}>
    <header className="account-heading"><h1>رسید پرداخت</h1></header>
    {!target ? <section className={styles.status}>
      <h2>رسید این پرداخت پیدا نشد</h2>
      <p>اگر مبلغی کسر شده، وضعیت پرداخت را در حساب خود بررسی کن.</p>
      <div className={styles.statusActions}>
        <Link prefetch={false} href="/credits" className="button secondary">خریدهای بسته</Link>
        <Link prefetch={false} href="/wallet" className="button ghost">کیف پول</Link>
        <Link prefetch={false} href="/history" className="button ghost">سابقهٔ پیام‌ها</Link>
      </div>
    </section> : <>
      <ServiceState />
      {data && (data.authenticated
        ? <ReceiptDetails key={`${data.session_identity ?? ''}:${target.kind}:${target.id}`} target={target} demo={data.demo_mode} />
        : <section className={styles.status}><AuthGate purpose="برای دیدن رسید، با شمارهٔ حساب خریدار وارد شو." /></section>)}
    </>}
  </div>;
}

function ReceiptDetails({ target: { kind, id }, demo }: { target: ReceiptTarget; demo: boolean }) {
  const destination = destinations[kind];
  const { data, reload } = useApp();
  const record = useProductFunnel(kind === 'purchase' ? exhaustedFunnelSession(data) : undefined);
  const [receipt, setReceipt] = useState<ReceiptData>();
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(true);
  const [revision, refresh] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let remaining = 15;
    let pending = true;
    let reading = false;
    setChecking(true);
    function resume() {
      clearTimeout(timer);
      if (pending && remaining > 0 && !reading && !document.hidden && navigator.onLine) void read();
    }
    async function read() {
      remaining--;
      reading = true;
      try {
        const result = await api<ReceiptData>(`${destination.api}/${id}`, { signal: controller.signal });
        if (controller.signal.aborted) return;
        setReceipt(result);
        setError('');
        pending = receiptOutcome(kind, kind === 'order' ? result.financial_status ?? '' : result.status) === 'pending';
      } catch (failure) {
        if (controller.signal.aborted) return;
        if (failure instanceof ApiError && ['authentication_required', 'not_found'].includes(failure.code)) {
          setReceipt(undefined);
          pending = false;
        }
        setError(errorMessage(failure));
      } finally {
        reading = false;
        if (!controller.signal.aborted) {
          setChecking(false);
          if (pending && remaining > 0) timer = setTimeout(resume, 4000);
        }
      }
    }
    void read();
    document.addEventListener('visibilitychange', resume);
    window.addEventListener('online', resume);
    return () => {
      controller.abort(); clearTimeout(timer);
      document.removeEventListener('visibilitychange', resume);
      window.removeEventListener('online', resume);
    };
  }, [destination.api, id, kind, revision]);

  const status = kind === 'order' ? receipt?.financial_status ?? '' : receipt?.status ?? '';
  const outcome = receiptOutcome(kind, status);
  useEffect(() => {
    if (outcome === 'success' || outcome === 'returned') void reload();
  }, [outcome, reload]);
  const time = receipt?.credited_at || receipt?.paid_at || receipt?.created_at;
  const review = kind === 'purchase' && receipt ? creditReviewHref(receipt) : null;
  const resumeUrl = status === 'pending' ? receipt?.redirect_url : null;
  return <section className={`${styles.status} ${styles.receiptCard} ${outcome === 'success' ? styles.success : outcome === 'failure' ? styles.failure : ''}`}>
    <div aria-live="polite" aria-busy={checking || undefined} data-private-snapshot={!!receipt || undefined}>
      <h2><Icon name={outcome === 'success' ? 'check' : outcome === 'failure' ? 'info' : 'clock'} size={23} />
        {receipt ? titles[outcome] : error ? 'رسید در دسترس نیست' : 'در حال دریافت رسید'}</h2>
      {receipt && <>
        {outcome === 'pending' && <p>هنوز نتیجهٔ نهایی ثبت نشده است. اگر وجه از حسابت کم شده، دوباره پرداخت نکن و وضعیت همین پرداخت را بررسی کن.</p>}
        {outcome === 'success' && kind !== 'order' && <p>{receipt.gift
          ? 'پرداخت هدیه ثبت شد.'
          : kind === 'purchase' ? 'اعتبار بسته به حسابت اضافه شد.' : 'مبلغ به موجودی کیف پولت اضافه شد.'}</p>}
        {receipt.gift && <Link href="/gifts" prefetch={false}>هدیه‌های من</Link>}
        {outcome === 'failure' && <p>اعتباری ثبت نشده است. اگر وجه از حسابت کم شده، شناسهٔ زیر را برای پیگیری به پشتیبانی بده.</p>}
        {outcome === 'returned' && status === 'wallet_returned' && <p>مبلغ به کیف پولت برگشته است.</p>}
        {demo && <p className={styles.notice}>رسید آزمایشی است.</p>}
        <dl className={styles.receiptDetails}>
          <div><dt>{destination.label}</dt><dd>{receipt.name ?? destination.label}{receipt.message_count != null && <> · {number.format(receipt.message_count)} پیام</>}</dd></div>
          <div><dt>مبلغ</dt><dd>{toman(receipt.amount_toman)}</dd></div>
          {time && <div><dt>تاریخ</dt><dd><time dateTime={time}>{date.format(new Date(time))}</time></dd></div>}
          <div><dt>شناسهٔ درخواست</dt><dd><bdi dir="ltr">{id}</bdi></dd></div>
          {!demo && receipt.payment_reference && <div><dt>شمارهٔ مرجع بانکی</dt><dd><bdi dir="ltr">{receipt.payment_reference}</bdi></dd></div>}
        </dl>
      </>}
    </div>
    <ErrorBox message={error} focus={false} />
    <div className={styles.statusActions}>
      {(outcome === 'pending' || error) && <button className="button secondary" type="button" disabled={checking} onClick={() => refresh(value => value + 1)}>بررسی وضعیت</button>}
      {resumeUrl && <button className="button ghost" type="button" onClick={() => {
        record('payment_clicked', 'gateway');
        try {
          openPaymentGateway(resumeUrl, demo, () => record('gateway_redirect'));
        } catch (failure) {
          record('payment_error', 'invalid_gateway');
          setError(errorMessage(failure));
        }
      }}>وجهی کسر نشده؛ ادامهٔ همین پرداخت</button>}
      {review && <Link prefetch={false} href={review} className="button primary">بازبینی و تأیید همین پیام</Link>}
      {kind === 'purchase' && outcome === 'success' && !review && <Link prefetch={false} href="/#compose" className="button primary">نوشتن پیام</Link>}
      {outcome === 'failure' && <Link prefetch={false} href={destination.retry} className="button secondary">{kind === 'purchase' ? 'بازگشت به تعرفه‌ها' : kind === 'topup' ? 'بازگشت به کیف پول' : 'سابقهٔ پیام‌ها'}</Link>}
      {(outcome !== 'failure' || destination.retry !== destination.account) && <Link prefetch={false} href={destination.account} className="button ghost">{kind === 'purchase' ? 'خریدهای بسته' : kind === 'topup' ? 'کیف پول من' : 'سابقهٔ پیام‌ها'}</Link>}
    </div>
  </section>;
}
