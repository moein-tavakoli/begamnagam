"use client";

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, createIdempotencyKey, errorMessage, openPaymentGateway, type CreditPurchase, type MessagePackage } from '@/lib/api';
import { creditPaymentMethods } from '@/lib/credit-purchases';
import { normalizePhone, phoneInput, toman, validPhone } from '@/lib/format';
import { paymentReceiptHref } from '@/lib/payment-receipt';
import { useApp } from './app-provider';
import { AuthGate } from './auth-gate';
import { BusyButton, ErrorBox, ServiceState } from './feedback';
import { TermsDialog } from './terms-dialog';
import styles from './credit-shop.module.css';

type GiftStatus = 'unpaid' | 'ready' | 'accepted';
type Gift = { id: string; name: string; message_count: number; status: GiftStatus };
type ReceivedGift = Gift & { sender_name: string; reply_url: string | null };
type SentGift = Gift & { purchase_id: string };
type GiftList = { packages: MessagePackage[]; received: ReceivedGift[]; sent: SentGift[] };
type Method = 'gateway' | 'card' | 'wallet';

const count = new Intl.NumberFormat('fa-IR');
const labels: Record<Method, string> = { gateway: 'درگاه بانکی', card: 'کارت‌به‌کارت', wallet: 'کیف پول' };
const statuses: Record<GiftStatus, string> = {
  unpaid: 'در انتظار نتیجهٔ پرداخت',
  ready: 'پرداخت ثبت شد',
  accepted: 'پذیرفته شده',
};

export function PackageGifts() {
  const { data, reload } = useApp();
  const router = useRouter();
  const [list, setList] = useState<GiftList | null>(null);
  const [selectedId, setSelectedId] = useState<number>();
  const [recipient, setRecipient] = useState('');
  const [name, setName] = useState('');
  const [allowReply, setAllowReply] = useState(true);
  const [method, setMethod] = useState<Method>('gateway');
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const inFlight = useRef(false);
  const intent = useRef<{ payload: string; key: string } | null>(null);
  const generation = useRef(0);

  const refresh = useCallback(async (signal?: AbortSignal) => {
    const current = generation.current;
    try {
      const result = await api<GiftList>('/package-gifts', { signal });
      if (!signal?.aborted && current === generation.current) setList(result);
    } catch (reason) {
      if (!signal?.aborted && current === generation.current) setError(errorMessage(reason));
    }
  }, []);
  useEffect(() => {
    generation.current += 1;
    const controller = new AbortController();
    setList(null);
    setError('');
    setNotice('');
    setBusy(null);
    setRecipient('');
    setName('');
    setConsent(false);
    intent.current = null;
    inFlight.current = false;
    if (data?.authenticated) void refresh(controller.signal);
    return () => { controller.abort(); generation.current += 1; };
  }, [data?.authenticated, data?.session_identity, refresh]);

  const selected = list?.packages.find(item => item.id === selectedId)
    ?? list?.packages.find(item => item.gift_only) ?? list?.packages[0];
  const { gateway, card } = creditPaymentMethods(data);
  const methods: Method[] = [];
  if (gateway) methods.push('gateway');
  if (card) methods.push('card');
  if (data?.payment_options?.wallet_enabled) methods.push('wallet');
  const selectedMethod = methods.includes(method) ? method : methods[0];

  async function purchase(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (inFlight.current || !selected || !selectedMethod) return;
    if (!validPhone(recipient)) {
      setError('شمارهٔ موبایل گیرنده را درست وارد کن.');
      return;
    }
    const body = {
      package_id: selected.id, package_revision: selected.revision, recipient_phone: normalizePhone(recipient),
      sender_name: name.trim(), allow_reply: allowReply, payment_method: selectedMethod,
      wallet_consent: consent, wallet_terms_version: data?.payment_options?.wallet_terms_version,
    };
    const payload = JSON.stringify(body);
    if (intent.current?.payload !== payload) intent.current = { payload, key: createIdempotencyKey() };
    const current = generation.current;
    inFlight.current = true;
    setBusy('purchase');
    setError('');
    setNotice('');
    try {
      const result = await api<SentGift & { payment: CreditPurchase }>('/package-gifts', {
        method: 'POST', body, idempotencyKey: intent.current.key,
      });
      if (current !== generation.current) return;
      if (result.payment.redirect_url) openPaymentGateway(result.payment.redirect_url, !!data?.demo_mode);
      else if (result.payment.payment_method !== 'card') router.push(paymentReceiptHref({ kind: 'purchase', id: result.purchase_id }));
      else {
        setNotice('درخواست هدیه ثبت شد. شمارهٔ کارت و مراحل ثبت رسید را در «اعتبار پیام‌های من» ببین.');
        await refresh();
      }
    } catch (reason) {
      if (current === generation.current) setError(errorMessage(reason));
    } finally {
      if (current === generation.current) {
        inFlight.current = false;
        setBusy(null);
      }
    }
  }

  async function accept(gift: ReceivedGift) {
    if (inFlight.current) return;
    const current = generation.current;
    inFlight.current = true;
    setBusy(gift.id);
    setError('');
    setNotice('');
    try {
      const result = await api<ReceivedGift>(`/package-gifts/${gift.id}/accept`, { method: 'POST', body: {} });
      if (current !== generation.current) return;
      setList(previous => previous && { ...previous, received: previous.received.map(item => item.id === result.id ? result : item) });
      setNotice(`${count.format(result.message_count)} اعتبار به حسابت اضافه شد.`);
      await reload();
    } catch (reason) {
      if (current === generation.current) setError(errorMessage(reason));
    } finally {
      if (current === generation.current) {
        inFlight.current = false;
        setBusy(null);
      }
    }
  }

  return <div className={`account-page wrap ${styles.checkout}`}>
    <div className="account-heading"><h1>هدیهٔ پیام</h1></div>
    <div className={styles.stack}>
      <ServiceState />
      <ErrorBox message={error} />
      {notice && <p className={styles.notice} role="status">{notice}</p>}
      {data && !data.authenticated && <div className={styles.panel}>
        <AuthGate purpose="برای دیدن هدیه‌ها یا خرید بسته برای کسی، شمارهٔ خودت رو تأیید کن." />
      </div>}
      {list && <section className={styles.panel}>
        <h2>هدیه‌های دریافتی</h2>
        {!list.received.length && <p className={styles.muted}>هدیه‌ای برای این شماره ثبت نشده است.</p>}
        <div className={styles.stack}>
          {list.received.map(gift => <article key={gift.id} className={styles.status} data-private-snapshot>
            <h3>{gift.name}</h3>
            <p>{gift.sender_name || 'یکی از آشنایانت'} · {count.format(gift.message_count)} پیام</p>
            {gift.status === 'ready' ? <div className={styles.statusActions}>
              <BusyButton type="button" className="button primary" disabled={!!busy} busy={busy === gift.id} onClick={() => void accept(gift)}>پذیرش هدیه</BusyButton>
            </div> : <p>{statuses[gift.status]}</p>}
            {gift.reply_url && <div className={styles.statusActions}>
              <Link className="button ghost" href={gift.reply_url} prefetch={false}>پیام به فرستندهٔ هدیه</Link>
            </div>}
          </article>)}
        </div>
      </section>}
      {list && <section className={styles.panel}>
        <h2>خرید بسته برای کسی</h2>
        {selected && selectedMethod ? <form className={styles.giftForm} onSubmit={purchase}>
          <div className={styles.checkoutSummary}>
            <strong>{count.format(selected.message_count)} پیام · {toman(selected.price_toman)}</strong>
          </div>
          <label>بستهٔ هدیه
            <select value={selected.id} disabled={!!busy} onChange={event => setSelectedId(Number(event.target.value))}>
              {list.packages.map(item => <option key={item.id} value={item.id}>{item.name} · {toman(item.price_toman)}</option>)}
            </select>
          </label>
          <label>شمارهٔ موبایل گیرنده
            <input type="tel" dir="ltr" autoComplete="off" className="phone-number-input" inputMode="tel" required
              value={recipient} disabled={!!busy} onChange={event => setRecipient(phoneInput(event.target.value))} />
          </label>
          <label>نام نمایشی برای گیرنده (اختیاری)
            <input type="text" maxLength={40} autoComplete="off" value={name} disabled={!!busy} onChange={event => setName(event.target.value)} />
          </label>
          <label>روش پرداخت
            <select value={selectedMethod} disabled={!!busy} onChange={event => setMethod(event.target.value as Method)}>
              {methods.map(item => <option key={item} value={item}>{labels[item]}</option>)}
            </select>
          </label>
          <label className={styles.consent}>
            <input type="checkbox" checked={allowReply} disabled={!!busy} onChange={event => setAllowReply(event.target.checked)} />
            <span>گیرنده بعد از پذیرش بتواند بدون دیدن شماره‌ام به من پیام بدهد.</span>
          </label>
          <label className={styles.consent}>
            <input type="checkbox" required checked={consent} disabled={!!busy} onChange={event => setConsent(event.target.checked)} />
            <span>شرایط و اعتبار غیرقابل برداشت را می‌پذیرم. پس از تأیید پرداخت، اعلان هدیه برای این شماره فرستاده می‌شود و اعتبار با پذیرش به گیرنده می‌رسد.</span>
          </label>
          <TermsDialog />
          <BusyButton className="button primary" busy={busy === 'purchase'} disabled={!!busy}>
            خرید هدیه · {toman(selected.price_toman)}
          </BusyButton>
        </form> : <p className={styles.muted}>خرید بستهٔ هدیه فعلاً در دسترس نیست.</p>}
        {list.sent.length > 0 && <div className={styles.history}>
          <h3>هدیه‌های فرستاده‌شده</h3>
          {list.sent.map(gift => <Link key={gift.id} prefetch={false}
            href={gift.status === 'unpaid' ? '/credits' : paymentReceiptHref({ kind: 'purchase', id: gift.purchase_id })}>
            {gift.name}<span>{statuses[gift.status]}</span>
          </Link>)}
        </div>}
      </section>}
    </div>
  </div>;
}
