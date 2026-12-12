"use client";

import { useEffect, useRef, useState } from "react";
import { ArtworkMotionToggle } from "./artwork-motion-toggle";
import { HomeWordmark } from "./home-wordmark";
import styles from "./home-intro.module.css";

export function YaldaScene({ active }: { active: boolean }) {
  const stage = useRef<HTMLDivElement>(null);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    const root = stage.current;
    if (!root || !active) return;

    let inView = !("IntersectionObserver" in window);
    const syncVisibility = () => {
      root.dataset.motionVisible = String(inView && !document.hidden);
    };
    const observer = "IntersectionObserver" in window ? new IntersectionObserver(([entry]) => {
      inView = entry.isIntersecting;
      syncVisibility();
    }, { threshold: 0.15 }) : null;

    syncVisibility();
    root.dataset.motionReady = "true";
    observer?.observe(root);
    document.addEventListener("visibilitychange", syncVisibility);
    return () => {
      observer?.disconnect();
      document.removeEventListener("visibilitychange", syncVisibility);
      delete root.dataset.motionReady;
      delete root.dataset.motionVisible;
    };
  }, [active]);

  return <div ref={stage} className={styles.yaldaScene} data-motion-paused={paused || undefined}>
    <HomeWordmark />
    <img className={styles.yaldaArt} src="/images/yalda-pomegranate.webp" width={720} height={720} alt="" />
    <ArtworkMotionToggle className={styles.yaldaPause} paused={paused} onToggle={() => setPaused(value => !value)} />
  </div>;
}
