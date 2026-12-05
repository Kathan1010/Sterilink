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

// Two interlocking capsules form a medical cross: sterile + link.
export function Logo() {
  return (
    <svg className="logo" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">
      <rect x="8.25" y="2.75" width="7.5" height="18.5" rx="3.75" fill="none" stroke="currentColor" strokeWidth="2" />
      <rect x="2.75" y="8.25" width="18.5" height="7.5" rx="3.75" fill="none" stroke="currentColor" strokeWidth="2" />
    </svg>
  );
}
