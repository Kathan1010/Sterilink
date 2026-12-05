import heroPhoto from "./assets/hero-instruments.webp";

// Photo: César Badilla Miranda on Unsplash (Unsplash License).
export const PHOTO_CREDIT = {
  author: "César Badilla Miranda",
  url: "https://unsplash.com/photos/a-tray-with-surgical-instruments-on-top-of-it-Z6sbbTdPJTY",
};
export const heroPhotoStyle = { "--hero-photo": `url(${heroPhoto})` };

export function PageHead({ title, sub, children }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {sub && <p className="muted">{sub}</p>}
      </div>
      {children}
    </div>
  );
}

export function Logo() {
  return (
    <svg className="logo" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">
      <rect x="2.5" y="2.5" width="19" height="19" rx="6" fill="currentColor" />
      <path
        d="M8 12.5l2.6 2.6L16 9.7"
        fill="none"
        stroke="var(--surface)"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
