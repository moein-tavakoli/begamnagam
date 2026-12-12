"use client";

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { ConversionExposure } from './conversion-exposure';
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { api, ApiError, openPaymentGateway, createIdempotencyKey, errorMessage, type CreditPurchase } from '@/lib/api';
import { toman } from '@/lib/format';
import { useCheckoutPreviewId } from '@/lib/use-checkout-preview-id';
import { checkoutPreviewId, creditCheckoutHref, creditPaymentMethods, creditReviewHref, purchaseIntentAfterResponse, type PurchaseIntent } from '@/lib/credit-purchases';
import { openPurchase, receiptText, safeReceiptChannels } from '@/lib/manual-payments';
import { paymentReceiptHref } from '@/lib/payment-receipt';
import { exhaustedFunnelSession, useFunnelVisibility, useProductFunnel } from '@/lib/product-funnel';
import { useApp } from './app-provider';
import { AuthGate } from './auth-gate';
import { ErrorBox, ServiceState } from './feedback';
import { Icon } from './icons';
import styles from './credit-shop.module.css';

const fa = new Intl.NumberFormat('fa-IR');
const statuses: Record<string,string> = { credited:'بسته‌ات فعال شد', wallet_returned:'مبلغ به کیف پول برگشت؛ بسته فعال نشد', awaiting_transfer:'درخواست آماده است؛ پرداخت و ارسال رسید', awaiting_review:'رسیدت در انتظار بررسی ادمین است', rejected:'این رسید تأیید نشد', cancelled:'درخواست لغو شد', unknown:'نتیجه هنوز مشخص نیست؛ دوباره پرداخت نکن', pending:'در انتظار تأیید پرداخت', created:'درخواست خرید ثبت شد', verified:'در حال تکمیل اعتبار', failed:'پرداخت تأیید نشد؛ اعتباری اضافه نشده' };

function purchaseLabel(item: CreditPurchase) {
  if (item.gift?.status === 'ready') return 'پرداخت هدیه ثبت شد';
  return statuses[item.status] || 'در حال بررسی';
}

export function CreditPackages({ inline = false, previewId, preservePreview = false, packageId = null }: {
  inline?: boolean; previewId?: string; preservePreview?: boolean; packageId?: number | null;
}) {
  return inline && previewId ? <PreviewOffer previewId={previewId} preservePreview={preservePreview}/> : <CreditCheckout packageId={packageId}/>;
}

function PreviewOffer({ previewId, preservePreview }: { previewId: string; preservePreview: boolean }) {
  const { data } = useApp();
  const improved = data?.conversion_experiment?.inline_checkout ?? true;
  const starters = data?.message_packages?.filter(item => item.active && item.message_count === 3 && !item.experiment_only) ?? [];
  const starter = starters.find(item => item.price_toman === 10000) ?? starters[0];
  const paymentStatus = creditPaymentMethods(data).status;
  const open = paymentStatus === 'available';
  const session = exhaustedFunnelSession(data);
  const record = useProductFunnel(session);
  const offerDetail = open ? 'preview_open' : 'preview_closed';
  const offerLink = useFunnelVisibility<HTMLAnchorElement>(!!session && paymentStatus !== 'unknown',
    record, 'offer_seen', offerDetail);
  const showStarter = improved && open && !!starter;
  function recordOfferClick(detail: 'starter' | 'packages') {
    if (paymentStatus !== 'unknown') record('offer_seen', offerDetail);
    record('offer_clicked', detail);
  }
  const allPackages = improved || preservePreview ? creditCheckoutHref(previewId) : '/pricing';
  return <section className={styles.inline}>
    <ConversionExposure surface="preview" previewId={previewId}/>
    <h3>برای ادامه، اعتبار پیام بگیر</h3>
    {!open ? <p>خرید بسته فعلاً در دسترس نیست.</p> :
      improved ? <p>بعد از فعال‌شدن بسته، تا وقتی پیش‌نمایش معتبر است به همین متن برمی‌گردی. ارسال با تأیید خودت انجام می‌شود.</p> :
        <p>بسته‌های فعال را ببین و پس از خرید برای ارسال پیام برگرد.</p>}
    {showStarter && starter && <Link ref={offerLink} className="button primary" prefetch={false}
      href={creditCheckoutHref(previewId, starter.id)} onClick={() => recordOfferClick('starter')}>
      خرید بستهٔ {fa.format(starter.message_count)} پیام · {toman(starter.price_toman)} <Icon name="arrow" size={18}/>
    </Link>}
    <Link ref={!showStarter ? offerLink : undefined} className={showStarter ? "button ghost" : "button primary"}
      href={allPackages} prefetch={false} onClick={() => recordOfferClick('packages')}>
      {improved && open && starter ? 'بسته‌های دیگر' : improved ? 'مشاهدهٔ بسته‌های پیام' : 'انتخاب بستهٔ پیام'} <Icon name="arrow" size={18}/>
    </Link>
  </section>;
}

function CreditCheckout({ packageId }: { packageId: number | null }) {
  const {data,reload} = useApp();
  const session = exhaustedFunnelSession(data);
  const record = useProductFunnel(session);
  const checkoutSummary = useFunnelVisibility<HTMLDivElement>(!!session, record, 'checkout_seen');
  const router = useRouter();
  const boundPreview = useCheckoutPreviewId();
  const pricingHref = creditCheckoutHref(boundPreview ?? '');
  const [expiredPreview, setExpiredPreview] = useState(false);
  const returnToReview = useCallback(async (item: CreditPurchase) => {
    const href = creditReviewHref(item);
    if (item.status !== 'credited') return;
    await reload();
    if (href) router.replace(href);
  }, [reload, router]);
  const [method,setMethod]=useState<'card'|'gateway'>('gateway');
  const [consent,setConsent]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const [consentError,setConsentError]=useState(false);
  const consentInput = useRef<HTMLInputElement>(null);
  const [purchases,setPurchases]=useState<CreditPurchase[]>([]),[purchase,setPurchase]=useState<CreditPurchase|null>(null);
  const [listReady,setListReady]=useState(false),[uncertain,setUncertain]=useState(false);
  const intent=useRef<PurchaseIntent|null>(null),generation=useRef(0);
  const options=data?.payment_options;
  const selectedPackage=data?.message_packages?.find(item=>item.active && item.id===packageId);
  const pending=purchases.filter(item=>openPurchase(item.status));
  const { gateway, card, status: paymentStatus } = creditPaymentMethods(data);
  const enabled=method==='card' ? card : gateway;
  const load=useCallback(async()=>{
    const current=++generation.current;
    try {
      const result=await api<{purchases:CreditPurchase[]}>('/credit-purchases');
      if(current!==generation.current)return;
      setPurchases(result.purchases);setListReady(true);setError('');
      setPurchase(previous => result.purchases.find(item => item.id === previous?.id && item.payment_method === 'card') || null);
    } catch(e){if(current===generation.current){setError(errorMessage(e));setListReady(false);}}
  },[]);
  useEffect(()=>{
    setPurchases([]); setPurchase(null); setListReady(false); setConsent(false); setConsentError(false);
    setUncertain(false); setBusy(false); setError(''); intent.current = null;
    if(data?.authenticated) void load();
    return()=>{generation.current+=1;};
  },[data?.authenticated,data?.session_identity,packageId,load]);
  useEffect(()=>{
    if(intent.current)return;
    if(!gateway && card)setMethod('card');
    if(!card && gateway)setMethod('gateway');
  },[gateway,card]);
  function accept(result:CreditPurchase){
    if(result.payment_method==='card')setPurchase(result);
    setPurchases(items=>[result,...items.filter(p=>p.id!==result.id)]);
    if(intent.current) intent.current=purchaseIntentAfterResponse(intent.current,result);
    setUncertain(false);
  }
  async function buy(){
    if(!selectedPackage || !enabled || busy || !listReady || pending.length)return;
    record('checkout_seen');
    record('payment_clicked', method);
    if(!consent){record('payment_error', 'consent');setConsentError(true);consentInput.current?.focus();return;}
    const previewId = checkoutPreviewId(window.location.hash);
    setBusy(true);setError('');const current=++generation.current;
    intent.current ??= {packageId:selectedPackage.id,value:createIdempotencyKey()};
    try{
      const result=await api<CreditPurchase>('/credit-purchases',{method:'POST',idempotencyKey:intent.current.value,body:{...(previewId && {resume_preview_id:previewId}),package_id:selectedPackage.id,package_revision:selectedPackage.revision,payment_method:method,wallet_consent:consent,wallet_terms_version:options?.wallet_terms_version}});
      if(current!==generation.current)return;
      accept(result);
      if(result.redirect_url)openPaymentGateway(result.redirect_url,!!data?.demo_mode, () => record('gateway_redirect'));
      else if(result.payment_method!=='card')router.replace(paymentReceiptHref({ kind:'purchase', id:result.id }));
      else await returnToReview(result);
    } catch (e) {
      if (current === generation.current) {
        setError(errorMessage(e));
        const invalidReview = !!previewId && e instanceof ApiError &&
          ['not_found', 'preview_expired', 'reply_unavailable', 'share_link_unavailable'].includes(e.code);
        const invalidAmount = e instanceof ApiError && e.code === 'invalid_amount';
        const code = e instanceof ApiError ? e.code : undefined;
        if (invalidReview) record('payment_error', 'preview_expired');
        else if (code === 'package_changed' || code === 'payment_disabled' || code === 'payment_reconciliation' ||
                 code === 'invalid_gateway' || code === 'request_timeout') record('payment_error', code);
        else if (code === 'wallet_consent_required') record('payment_error', 'consent');
        else record('payment_error', 'request_failed');
        setExpiredPreview(invalidReview);
        setUncertain(!invalidReview && !invalidAmount);
        if (invalidReview || invalidAmount) intent.current = null;
      }
    }
    finally{if(current===generation.current)setBusy(false);}
  }
  async function update(item:CreditPurchase,path='',body?:unknown){
    setBusy(true);setError('');const current=++generation.current;
    try{
      const result=await api<CreditPurchase>(`/credit-purchases/${item.id}${path}`,path?{method:'POST',body}:{ });
      if(current!==generation.current)return;
      accept(result);await returnToReview(result);
    }catch(e){if(current===generation.current)setError(errorMessage(e));}
    finally{if(current===generation.current)setBusy(false);}
  }
  return <div className={packageId ? styles.checkout : styles.shop} data-credit-shop="true" aria-busy={busy || undefined}>
    <div className={styles.stack}>
      <ServiceState/>
      <ErrorBox message={error}/>
      {expiredPreview && boundPreview && <div className={styles.notice}>
        <p>می‌توانی پیام را از نو آماده کنی یا بسته را برای استفادهٔ بعدی بخری.</p>
        <Link href="/#compose" className="button primary">آماده‌کردن پیام تازه</Link>
        <button type="button" className="button ghost" onClick={() => {
          const path = selectedPackage ? `/credits?package=${selectedPackage.id}` : '/credits';
          setExpiredPreview(false); setConsent(false); setConsentError(false); setError('');
          window.history.replaceState(window.history.state, '', path);
          window.dispatchEvent(new Event('hashchange'));
        }}>ادامهٔ خرید بدون این پیام</button>
      </div>}
      {uncertain && <div className={styles.notice}>نتیجهٔ درخواست قبلی مشخص نیست. ابتدا وضعیت را بررسی کن؛ برای تکرار همان درخواست، بسته و روش را تغییر نده.<button className="text-button" type="button" disabled={busy} onClick={()=>void load()}>بررسی خریدهای من</button></div>}
      {pending.filter(item=>item.id!==purchase?.id).map(item=><div className={styles.notice} key={item.id}><p>{item.name} · {purchaseLabel(item)}</p>
        {item.payment_method==='card' ? <button className="button ghost" disabled={busy} type="button" onClick={()=>setPurchase(item)}>مشاهده و پیگیری</button>
          : <Link className="button ghost" href={paymentReceiptHref({ kind:'purchase', id:item.id })} prefetch={false}>پیگیری همین پرداخت</Link>}
      </div>)}
      {purchase && <PurchaseResult key={purchase.id} purchase={purchase} demo={!!data?.demo_mode} busy={busy} onUpdate={update}/>}
      {data && !selectedPackage && <section className={styles.panel}>
        {!!packageId && <p>این بسته در دسترس نیست.</p>}
        <Link href={pricingHref} prefetch={false} className={`button primary ${styles.paymentButton}`}>مشاهدهٔ بسته‌ها و تعرفه‌ها <Icon name="arrow" size={18}/></Link>
        {!data.authenticated && <AuthGate purpose="برای دیدن اعتبار و خریدهای قبلی، شمارهٔ خودت را تأیید کن."/>}
        {data.authenticated && <Link className="button ghost" href="/gifts" prefetch={false}>هدیهٔ پیام</Link>}
      </section>}
      {selectedPackage && !pending.length && <section className={styles.panel}>
        <ConversionExposure surface="credits"/>
        <div ref={checkoutSummary} className={styles.checkoutSummary}>
          <div><h2>{selectedPackage.name}</h2><p>{fa.format(selectedPackage.message_count)} پیام</p></div>
          <strong>{toman(selectedPackage.price_toman)}</strong>
        </div>
        {paymentStatus !== 'available' && <p className={styles.notice}>{paymentStatus === 'closed'
          ? 'پرداخت برای این بسته فعلاً در دسترس نیست.' : 'وضعیت روش پرداخت هنوز مشخص نیست.'}</p>}
        {gateway && card && <fieldset className={styles.choices} disabled={busy || uncertain} aria-label="روش پرداخت">
          {(['gateway', 'card'] as const).map(option => <label className={styles.choice} key={option}>
            <input type="radio" name="payment-method" checked={method===option} onChange={()=>{setMethod(option);intent.current=null;}}/>
            <strong>{option==='gateway' ? 'درگاه بانکی' : 'کارت‌به‌کارت'}</strong>
          </label>)}
        </fieldset>}
        {data?.authenticated && enabled ? <>
          <div className={`${styles.checkoutConsent} ${consentError ? styles.consentInvalid : ''}`}>
            <label className={styles.consent}>
              <input ref={consentInput} type="checkbox" checked={consent} disabled={busy} aria-invalid={consentError || undefined}
                aria-describedby={consentError ? 'checkout-consent-error' : undefined}
                onChange={event=>{setConsent(event.target.checked);if(event.target.checked)setConsentError(false);}}/>
              <span><strong>شرایط استفاده را می‌پذیرم.</strong><small>اعتبار خرید برای خدمات سایت است و برداشت بانکی ندارد. برگشت هزینه به کیف پول انجام می‌شود.</small></span>
            </label>
            <Link href="/privacy" className="text-button" prefetch={false}>متن کامل شرایط</Link>
          </div>
          {consentError && <p id="checkout-consent-error" className={styles.consentWarning} role="alert"><Icon name="info" size={19}/> برای ادامه، تیک پذیرش شرایط را بزن.</p>}
          <button className={`button primary ${styles.pay} ${styles.paymentButton}`} type="button"
            disabled={busy || !listReady || (expiredPreview && !!boundPreview)} onClick={()=>void buy()}>
            {busy?<><span className="spinner"/> در حال ثبت…</>:uncertain?'تکرار همان درخواست':method==='card'?'دریافت شمارهٔ کارت':data?.demo_mode?'پرداخت آزمایشی':'پرداخت بانکی'}
            <Icon name="arrow" size={18}/>
          </button>
          {!listReady && <button className="text-button" type="button" disabled={busy} onClick={()=>void load()}>دریافت وضعیت خریدهای قبلی</button>}
        </> : !data?.authenticated && paymentStatus === 'available' && <AuthGate purpose="برای خرید بسته، شمارهٔ خودت را تأیید کن."/>}
        <Link href={pricingHref} prefetch={false} className="text-button">بازگشت به تعرفه‌ها</Link>
      </section>}
    </div>
    {!packageId && <aside className={styles.stack}>
      {data?.authenticated && <section className={styles.balance}><h2>موجودی پیام‌های تو</h2><div className={styles.balances}><p>{data.prepared_gifts_only ? 'هدیهٔ پیام آماده' : 'ارسال رایگان'}<strong>{data.unlimited_free_sends ? "نامحدود" : fa.format(data.prepared_gifts_remaining ?? data.free_sends_remaining ?? 0)}</strong></p><p>اعتبار بسته<strong>{fa.format(data.purchased_sends_remaining??0)}</strong></p></div></section>}
      {purchases.length>0 && <details className={styles.history} data-private-snapshot><summary>خریدهای اخیر من</summary>{purchases.slice(0,12).map(item=>{
        const label = <>{item.name} · {fa.format(item.message_count)} پیام<span>{purchaseLabel(item)} · {toman(item.amount_toman)}</span></>;
        return item.payment_method==='card' ? <button type="button" disabled={busy} key={item.id} onClick={()=>setPurchase(item)}>{label}</button>
          : <Link key={item.id} href={paymentReceiptHref({ kind:'purchase', id:item.id })} prefetch={false}>{label}</Link>;
      })}</details>}
    </aside>}
  </div>;
}

function PurchaseResult({purchase,demo,busy,onUpdate}:{purchase:CreditPurchase;demo:boolean;busy:boolean;onUpdate:(p:CreditPurchase,path?:string,body?:unknown)=>Promise<void>}){
  const [copied,setCopied]=useState('');
  const resultRef=useRef<HTMLElement>(null);
  useEffect(()=>{resultRef.current?.focus({preventScroll:true});resultRef.current?.scrollIntoView({block:'start',behavior:'instant'});},[]);
  const active=purchase.status==='awaiting_transfer',review=purchase.status==='awaiting_review';
  const reviewHref = creditReviewHref(purchase);
  const channels=safeReceiptChannels(purchase.receipt_channels);
  async function copy(value:string,label:string){try{await navigator.clipboard.writeText(value);setCopied(label+' کپی شد.');}catch{setCopied('کپی خودکار انجام نشد؛ متن نمایش‌داده‌شده را انتخاب و کپی کن.');}}
  async function submit(event:FormEvent<HTMLFormElement>){event.preventDefault();const form=new FormData(event.currentTarget);await onUpdate(purchase,'/receipt',{receipt_sent:form.get('receipt_sent')==='on',reference:String(form.get('reference')||'')});}
  return <section className={`${styles.status} ${purchase.status==='credited'?styles.success:''}`} data-private-snapshot aria-label="وضعیت خرید" role="status" ref={resultRef} tabIndex={-1}>
    <h2><Icon name={purchase.status==='credited'?'check':'clock'} size={22}/>{purchaseLabel(purchase)}</h2>
    <p>{purchase.name} · {fa.format(purchase.message_count)} پیام · <strong>{toman(purchase.amount_toman)}</strong></p>
    <p className={styles.muted}>شناسهٔ خرید: <bdi>{purchase.id}</bdi></p>
    {demo && <p className={styles.notice}>این خرید آزمایشی است؛ هیچ وجهی منتقل نمی‌شود و اعتبار آن فقط در محیط آزمایشی است.</p>}
    {purchase.status==='rejected' && <p>دلیل بررسی: {purchase.review_note || 'برای پیگیری با پشتیبانی تماس بگیر.'}</p>}
    {active && purchase.card && <><p>مبلغ دقیق بسته را به کارت زیر واریز کن، سپس تصویر رسید و شناسهٔ خرید را برای پشتیبانی بفرست.</p><div className={styles.bankCard}><small>{purchase.card.bank_name || "کارت مقصدِ همین درخواست"}</small><bdi dir="ltr">{purchase.card.number.replace(/(.{4})(?=.)/g,'$1 ')}</bdi><p>{purchase.card.holder}</p><button type="button" className={styles.copyButton} onClick={()=>void copy(purchase.card!.number,'شمارهٔ کارت')}>کپی شمارهٔ کارت</button></div></>}
    {review && <p>ثبت ارسال رسید انجام شد. اعتبار پس از تطبیق و تأیید ادمین اضافه می‌شود؛ دوباره واریز نکن.</p>}
    {(active || review || purchase.status==='credited') && <div className={styles.receipt}>
      <h3>{purchase.status==='credited'?'ارسال رسید برای پشتیبانی':'ارسال تصویر رسید'}</h3>
      <p>{purchase.status==='credited'?'بسته فعال است. در صورت نیاز، تصویر رسید و مشخصات خرید را از راه‌های زیر برای پشتیبانی بفرست.':'متن زیر را همراه تصویر رسید در بله یا تلگرام برای پشتیبانی بفرست.'}</p>
      <pre>{receiptText(purchase)}</pre><button className="button ghost" type="button" onClick={()=>void copy(receiptText(purchase),'مشخصات خرید')}>کپی مشخصات خرید</button>
      <div className={styles.receiptLinks}>{channels.map(channel=><a className="button ghost" key={channel.name} href={channel.url} target="_blank" rel="noopener noreferrer">{channel.name==='bale'?'ارسال رسید در بله':'ارسال رسید در تلگرام'} ↗<span className="sr-only">در زبانهٔ جدید</span></a>)}</div>
      {!channels.length && <p className={styles.muted}>راه ارتباط ارسال رسید هنوز تنظیم نشده است. شناسهٔ خرید را برای پیگیری نگه دار.</p>}
      {active && <form className={styles.receiptForm} onSubmit={submit}>
        <label>شمارهٔ پیگیری بانکی (اختیاری)<input type="text" name="reference" minLength={6} maxLength={64} inputMode="numeric" autoComplete="off" dir="ltr" placeholder="شمارهٔ روی رسید" disabled={busy}/></label>
        <label className={styles.consent}><input type="checkbox" name="receipt_sent" required disabled={busy}/><span>تصویر رسید و شناسهٔ این خرید را برای پشتیبانی فرستادم.</span></label>
        <button className="button primary" disabled={busy}>{busy?'در حال ثبت…':'رسید را فرستادم؛ ثبت برای بررسی'}</button>
      </form>}
    </div>}
    <p className={styles.muted} aria-live="polite">{copied}</p>
    <div className={styles.statusActions}>
      <button type="button" className="button ghost" disabled={busy} onClick={()=>void onUpdate(purchase)}>بررسی وضعیت</button>
      {active && <button type="button" className="button ghost" disabled={busy} onClick={()=>{if(window.confirm('فقط اگر وجهی واریز نکرده‌ای، درخواست را لغو کن. لغو شود؟'))void onUpdate(purchase,'/cancel-card',{});}}>واریز نکردم؛ لغو درخواست</button>}
      {purchase.status==='credited' && purchase.resume_status==='unavailable' && <p>اعتبار بسته در حسابت ثبت شده. برای ارسال، پیش‌نمایش تازه بساز.</p>}
      {purchase.status==='credited' && <Link prefetch={false} href={reviewHref ?? "/#compose"} className="button primary">{reviewHref ? 'بازبینی و تأیید همین پیام' : 'حالا پیام بنویس'} <Icon name="arrow" size={17}/></Link>}
    </div>
  </section>;
}
