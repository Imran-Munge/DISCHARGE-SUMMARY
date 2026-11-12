import Image from "next/image";

type BrandLogoProps = {
  className?: string;
  tagline?: string;
};

export function BrandMark({ className }: { className?: string }) {
  return (
    <Image
      className={className}
      src="/discharge-summary-mark.svg"
      alt=""
      width={32}
      height={32}
      priority
    />
  );
}

export function BrandLogo({ className, tagline }: BrandLogoProps) {
  return (
    <span className={`brand-lockup${className ? ` ${className}` : ""}`}>
      <BrandMark className="brand-mark-image" />
      <span className="brand-lockup-copy">
        <span className="brand-name">discharge<span>summary</span></span>
        {tagline && <small>{tagline}</small>}
      </span>
    </span>
  );
}
