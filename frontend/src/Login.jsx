import { useState } from "react";
import { login } from "./api";
import { Logo, heroPhotoStyle } from "./ui";

// The hosted demo opts in with public demo credentials at build time.
const DEMO_USERS = [
  {
    username: "scheduler1",
    password: import.meta.env.DEV ? "sched123" : import.meta.env.VITE_DEMO_SCHEDULER1_PASSWORD,
    label: "ENT scheduler",
  },
  {
    username: "staff1",
    password: import.meta.env.DEV ? "staff123" : import.meta.env.VITE_DEMO_STAFF1_PASSWORD,
    label: "Sterilisation staff",
  },
  {
    username: "admin1",
    password: import.meta.env.DEV ? "admin123" : import.meta.env.VITE_DEMO_ADMIN1_PASSWORD,
    label: "Admin",
  },
].filter((user) => user.password);

export default function Login({ onLoggedIn, expired, onBack }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    setError(null);
    setLoading(true);
    try {
      const data = await login(username, password);
      onLoggedIn(data);
    } catch (err) {
      setError(err.message === "Failed to fetch" ? "Can't reach the Sterilink API. Is the backend running?" : err.message);
    } finally {
      setLoading(false);
    }
  }

  function fillDemo(user) {
    setUsername(user.username);
    setPassword(user.password);
    setError(null);
  }

  return (
    <main className="login">
      <aside className="login-aside" aria-hidden="true" style={heroPhotoStyle}>
        <div className="brand brand-dark">
          <Logo />
          <span>Sterilink</span>
        </div>
        <blockquote>
          Every set <em>sterile</em>, thirty minutes before the first incision.
        </blockquote>
        <p>Theatre schedules and autoclave planning, in one place.</p>
      </aside>

      <div className="login-panel enter">
        <button type="button" className="login-back" onClick={onBack}>
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
            <path d="M10 4L6 8l4 4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          Back to overview
        </button>
        <h1>Welcome back</h1>
        <p className="lede">Sign in with your Sterilink account.</p>

        {expired && !error && <div className="notice notice-info">Your session expired. Sign in again to continue.</div>}

        <form onSubmit={handleSubmit} className="stack">
          <label className="field">
            <span>Username</span>
            <input
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="username"
              autoFocus
              required
            />
          </label>
          <label className="field">
            <span>Password</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="current-password"
              required
            />
          </label>

          {error && (
            <div className="notice notice-bad" role="alert">
              {error}
            </div>
          )}

          <button type="submit" className="btn btn-primary btn-block" disabled={loading}>
            {loading ? "Signing in…" : "Sign in"}
          </button>
        </form>

        {DEMO_USERS.length > 0 && (
          <div className="demo">
            <span className="eyebrow">Demo accounts</span>
            <div className="demo-list">
              {DEMO_USERS.map((u) => (
                <button key={u.username} type="button" className="demo-user" onClick={() => fillDemo(u)}>
                  <span>{u.label}</span>
                  <code>{u.username}</code>
                </button>
              ))}
            </div>
          </div>
        )}
      </div>
    </main>
  );
}
