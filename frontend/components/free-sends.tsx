"use client";

import { useApp } from "./app-provider";
import { Icon } from "./icons";

export function FreeSendsBalance({ compact = false }: { compact?: boolean } = {}) {
  const { data } = useApp();
  if (!data?.authenticated || data.free_sends_remaining === undefined) return null;
  if (data.unlimited_free_sends) return <p className={`free-sends-balance small${compact ? " is-compact" : ""}`} role="status">
    {data.prepared_gifts_only ? 'ارسال رایگان نامحدود پیام آماده' : 'ارسال رایگان نامحدود برای این حساب'}</p>;
  const number = new Intl.NumberFormat("fa-IR");
  return (
    <p className={`free-sends-balance small${compact ? " is-compact" : ""}`} role="status">
      {!compact && <Icon name="sparkle" size={17} />}
      {data.prepared_gifts_only ? <>هدیهٔ پیام آماده: {number.format(data.prepared_gifts_remaining ?? 0)}</>
        : <>{compact ? "هدیه:" : "ارسال هدیهٔ باقی‌مانده:"} {number.format(data.free_sends_remaining)} از {number.format(data.free_sends_total ?? 3)}</>}
      {" · اعتبار بسته: "}{number.format(data.purchased_sends_remaining ?? 0)}
    </p>
  );
}
