import Script from "next/script";
import { useSyncExternalStore } from "react";

// Keep the official, static embed verbatim, including its referrer policies.
const enamadBadge = {
  __html: "<a referrerpolicy='origin' target='_blank' href='https://trustseal.enamad.ir/?id=8406583&Code=cr266t1ffs6ZtJuurvP5qq86lSY8HlrK'><img referrerpolicy='origin' src='https://trustseal.enamad.ir/logo.aspx?id=8406583&Code=cr266t1ffs6ZtJuurvP5qq86lSY8HlrK' alt='' style='cursor:pointer' code='cr266t1ffs6ZtJuurvP5qq86lSY8HlrK'></a>",
};

const desktopQuery = "(min-width: 1024px)";

function subscribeToDesktop(notify: () => void) {
  const media = window.matchMedia(desktopQuery);
  media.addEventListener("change", notify);
  return () => media.removeEventListener("change", notify);
}

let zibalBadge: HTMLAnchorElement | null = null;

function mountZibalBadge() {
  if (!zibalBadge) {
    // Next appends the script to the body, and the vendor inserts the badge next to it.
    const vendorBadge = document.getElementById("zibal-trust-badge");
    const image = vendorBadge?.querySelector("img");
    vendorBadge?.remove();
    if (!image) return;

    zibalBadge = document.createElement("a");
    zibalBadge.id = "zibal-trust-badge";
    zibalBadge.href = `https://gateway.zibal.ir/trustMe/${window.location.hostname}`;
    zibalBadge.target = "_blank";
    zibalBadge.rel = "noopener";
    zibalBadge.append(image);
  }

  // Next caches the script across navigation. Reuse its logo when home remounts.
  document.getElementById("zibal")?.append(zibalBadge);
}

export function HomeTrustMarks({ active }: { active: boolean }) {
  const desktop = useSyncExternalStore(subscribeToDesktop, () => window.matchMedia(desktopQuery).matches, () => false);
  return (
    <aside className="home-trust-marks" aria-label="جایگاه نمادها و درگاه پرداخت">
      <div className="home-trust-slot" data-mark="enamad" data-home-enter="trust-first">
        <div className="home-enamad-badge" aria-label="نماد اعتماد الکترونیکی" dangerouslySetInnerHTML={enamadBadge} />
      </div>
      <div className="home-trust-slot" data-mark="zibal" data-home-enter="trust-last">
        <div id="zibal" className="home-zibal-badge" />
        {active && desktop && <Script
          src="https://zibal.ir/trust/scripts/zibal-trust-v4.js"
          type="text/javascript"
          onReady={mountZibalBadge}
        />}
      </div>
    </aside>
  );
}
