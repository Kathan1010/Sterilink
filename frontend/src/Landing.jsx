import { useEffect, useRef, useState } from "react";
import { Logo, PHOTO_CREDIT, heroPhotoStyle } from "./ui";
import "./landing.css";

const REPO_URL = "https://github.com/Kathan1010/Sterilink";

// Every claim on this page maps to something the backend or schema already does.
const STEPS = [
  {
    n: "01",
    title: "Register the operation",
    body: "An ENT scheduler picks a procedure and a start time. Its instruments and linen come from the procedure's requirement list, so nothing is typed twice.",
  },
  {
    n: "02",
    title: "Plan every batch",
    body: "An earliest-deadline-first planner groups the equipment by sterilisation process and books autoclave cycles that finish at least 30 minutes before the first incision.",
  },
  {
    n: "03",
    title: "Recover from failure",
    body: "If an autoclave fails mid-cycle, its load is treated as not sterile. Sterilink books a full new cycle elsewhere and tells ENT only when an operation is really at risk.",
  },
];

const ROLES = [
  {
    role: "ENT scheduler",
    body: "Registers operations, sees whether equipment will be ready, and only hears from Sterilink when a delay is real.",
  },
  {
    role: "Sterilisation staff",
    body: "Gets each new request with its batch plan, starts and completes cycles, and reports failures or maintenance.",
  },
  {
    role: "Admin",
    body: "Sees every operation, batch and notification across both departments, and can act on all of them.",
  },
];

const RULES = [
  "No two active cycles overlap on one autoclave",
  "A batch never exceeds its autoclave's capacity",
  "Equipment only goes into an autoclave running its process",
  "Stock is never committed to two operations at once",
  "An interrupted cycle never counts as sterile",
];

const FAQ = [
  {
    q: "What does “ready on time” mean here?",
    a: "A batch counts as on time when its cycle ends at least 30 minutes before the operation starts. That buffer leaves room to cool, check and deliver the set to theatre.",
  },
  {
    q: "What happens when an autoclave breaks down?",
    a: "Its running batch becomes FAILED and its planned batches become AFFECTED. The replanner searches the other compatible autoclaves for the earliest slot, books a full new cycle, and re-evaluates every operation that depended on the old ones.",
  },
  {
    q: "Who gets notified, and when?",
    a: "The sterilisation team receives every new request and every revised plan. ENT staff get a delay alert only when no alternative meets the deadline, and a follow-up once the risk clears.",
  },
  {
    q: "Can the planner double-book something by mistake?",
    a: "No. Overlaps, capacity, process mismatches and equipment over-commitment are rejected by PostgreSQL constraints and triggers, whichever client performs the write.",
  },
  {
    q: "Is there real hardware behind the simulation?",
    a: "Not yet. Cycle start, completion, failure and maintenance are driven from the Sterilisation tab against the real database, so the planning and recovery logic is exactly what would run in production.",
  },
];

function useReveal() {
  const ref = useRef(null);
  useEffect(() => {
    const root = ref.current;
    if (!root) return;
    const items = root.querySelectorAll(".reveal");
    if (!("IntersectionObserver" in window)) {
      items.forEach((el) => el.classList.add("visible"));
      return;
    }
    const io = new IntersectionObserver(
      (entries) => {
        entries.forEach((e) => {
          if (e.isIntersecting) {
            e.target.classList.add("visible");
            io.unobserve(e.target);
          }
        });
      },
      { threshold: 0.15, rootMargin: "0px 0px -50px 0px" },
    );
    items.forEach((el) => io.observe(el));
    return () => io.disconnect();
  }, []);
  return ref;
}

function Stagger({ text, as: Tag = "span", className = "", base = 0 }) {
  const words = text.split(" ");
  return (
    <Tag className={`stagger ${className}`} aria-label={text} style={{ "--base-delay": `${base}s` }}>
      {words.map((w, i) => (
        <span key={i} className="stagger-item" style={{ "--index": i }} aria-hidden="true">
          {w}
          {i < words.length - 1 ? " " : ""}
        </span>
      ))}
    </Tag>
  );
}

export default function Landing({ onSignIn }) {
  const ref = useReveal();
  const [open, setOpen] = useState(0);

  return (
    <div className="landing" ref={ref}>
      {/* Chapter 1: the hook */}
      <header className="lp-hero" style={heroPhotoStyle}>
        <div className="lp-hero-media" aria-hidden="true" />
        <nav className="lp-nav">
          <div className="brand brand-dark">
            <Logo />
            <span>Sterilink</span>
          </div>
          <button className="lp-link" onClick={onSignIn}>
            Sign in
          </button>
        </nav>

        <div className="lp-hero-inner">
          <span className="lp-badge stagger-fade" style={{ "--d": "0s" }}>
            ENT theatres · Central sterile services
          </span>
          <Stagger as="h1" className="lp-title" text="Sterile instruments, ready before every incision." base={0.1} />
          <p className="lp-sub stagger-fade" style={{ "--d": "0.5s" }}>
            Sterilink links the theatre schedule to the autoclaves, plans every sterilisation batch around the
            operation it serves, and replans on its own when a machine fails.
          </p>

          <div className="lp-card stagger-fade" style={{ "--d": "0.65s" }}>
            <div>
              <span className="lp-card-label">Ready buffer</span>
              <div className="lp-card-value">
                30 <em>minutes</em>
              </div>
              <p>before every first incision, for every set, on every autoclave.</p>
            </div>
            <button className="lp-cta" onClick={onSignIn}>
              Open the dashboard
            </button>
          </div>
        </div>
        <p className="lp-credit">
          Photo by{" "}
          <a href={PHOTO_CREDIT.url} target="_blank" rel="noreferrer">
            {PHOTO_CREDIT.author}
          </a>
        </p>
        <div className="lp-hero-fade" aria-hidden="true" />
      </header>

      <main>
        {/* Chapter 2: the story */}
        <section className="lp-section lp-story">
          <p className="reveal">
            Every ENT procedure depends on a precise set of instruments and linen. When the theatre list and the
            sterile services department are coordinated by phone and whiteboard, sets arrive <em>late</em>, the
            same tray is promised twice, and one broken autoclave quietly derails the afternoon. Sterilink treats the
            schedule, the stock, the machines and their cycles as <em>one model</em>, so the plan is always
            something the hospital can actually keep.
          </p>
        </section>

        {/* Chapter 3: the steps */}
        <section className="lp-section">
          <div className="lp-head reveal">
            <span className="eyebrow">How it works</span>
            <h2>
              From booking to <em>sterile</em>, in three steps
            </h2>
          </div>
          <div className="lp-steps">
            {STEPS.map((s, i) => (
              <article key={s.n} className="lp-step reveal" style={{ "--delay": `${i * 0.12}s` }}>
                <span className="lp-step-n">{s.n}</span>
                <h3>{s.title}</h3>
                <p>{s.body}</p>
              </article>
            ))}
          </div>
        </section>

        {/* Chapter 4: the pause */}
        <section className="lp-section">
          <div className="lp-timeline reveal">
            <div className="lp-timeline-head">
              <span className="eyebrow">The life of one operation</span>
              <h2>
                Planned <em>backwards</em> from the incision
              </h2>
            </div>
            <ol className="lp-track">
              <li>
                <span className="lp-time">08:25</span>
                <b>Linen cycle</b>
                <span>Steam at 121°C, 45 min</span>
              </li>
              <li>
                <span className="lp-time">08:40</span>
                <b>Instrument cycle</b>
                <span>Steam at 134°C, 30 min</span>
              </li>
              <li className="lp-track-buffer">
                <span className="lp-time">09:10</span>
                <b>Everything sterile</b>
                <span>30-minute ready buffer begins</span>
              </li>
              <li className="lp-track-end">
                <span className="lp-time">09:40</span>
                <b>Tonsillectomy starts</b>
                <span>Sets are on the trolley</span>
              </li>
            </ol>
          </div>
        </section>

        {/* Chapter 5: the value */}
        <section className="lp-section">
          <div className="lp-head reveal">
            <span className="eyebrow">Built for both sides of the corridor</span>
            <h2>
              One plan, <em>three</em> points of view
            </h2>
          </div>
          <div className="lp-roles">
            {ROLES.map((r, i) => (
              <article key={r.role} className="lp-role reveal" style={{ "--delay": `${i * 0.12}s` }}>
                <h3>{r.role}</h3>
                <p>{r.body}</p>
              </article>
            ))}
          </div>
          <div className="lp-rules reveal">
            <div>
              <span className="lp-rules-label">Enforced by the database</span>
              <p>These hold whichever client writes the data, not just this app.</p>
            </div>
            <ul>
              {RULES.map((r) => (
                <li key={r}>{r}</li>
              ))}
            </ul>
          </div>
        </section>

        {/* Chapter 6: the answers */}
        <section className="lp-section lp-faq-wrap">
          <div className="lp-head reveal">
            <span className="eyebrow">Questions</span>
            <h2>
              The <em>fine print</em>, answered
            </h2>
          </div>
          <div className="lp-faq">
            {FAQ.map((f, i) => {
              const isOpen = open === i;
              return (
                <div key={f.q} className={`lp-faq-card reveal ${isOpen ? "open" : ""}`}>
                  <button
                    className="lp-faq-q"
                    aria-expanded={isOpen}
                    aria-controls={`faq-${i}`}
                    onClick={() => setOpen(isOpen ? -1 : i)}
                  >
                    {f.q}
                    <svg className="lp-chevron" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
                      <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                    </svg>
                  </button>
                  <div className="lp-faq-body" id={`faq-${i}`} role="region">
                    <div>
                      <p>{f.a}</p>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      </main>

      {/* Chapter 7: the farewell */}
      <footer className="lp-footer">
        <div className="lp-footer-inner">
          <div>
            <div className="brand brand-dark">
              <Logo />
              <span>Sterilink</span>
            </div>
            <p className="lp-footer-line">
              Sterilisation scheduling for <em>ENT surgery</em>.
            </p>
          </div>
          <div className="lp-footer-links">
            <button className="lp-link" onClick={onSignIn}>
              Sign in
            </button>
            <a className="lp-link" href={REPO_URL} target="_blank" rel="noreferrer">
              Source on GitHub
            </a>
          </div>
        </div>
      </footer>
    </div>
  );
}
