import styles from "./letter-flight.module.css";

export function ArtworkMotionToggle({ paused, onToggle, className }: {
  paused: boolean;
  onToggle: () => void;
  className?: string;
}) {
  return <button className={className ? `${styles.pause} ${className}` : styles.pause} data-home-enter="pause"
    type="button" aria-label="توقف حرکت تصویر" aria-pressed={paused}
    title={paused ? "ادامهٔ حرکت تصویر" : "توقف حرکت تصویر"} onClick={onToggle}>
    <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" fill="currentColor">
      {paused ? <path d="m5 3 8 5-8 5Z" /> : <><rect x="4" y="3" width="3" height="10" rx="1" /><rect x="10" y="3" width="3" height="10" rx="1" /></>}
    </svg>
  </button>;
}
