import { useCallback, useEffect, useState } from "react";
import Landing from "./Landing";
import Login from "./Login";
import Dashboard from "./Dashboard";
import { setUnauthorizedHandler } from "./api";

const STORAGE_KEY = "sterilink.session";

function loadSession() {
  try {
    return JSON.parse(sessionStorage.getItem(STORAGE_KEY)) || null;
  } catch {
    return null;
  }
}

export default function App() {
  const [session, setSession] = useState(loadSession);
  const [expired, setExpired] = useState(false);
  const [view, setView] = useState(() => session ? "dashboard" : "landing");

  const signIn = useCallback((data) => {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(data));
    setExpired(false);
    setSession(data);
    setView("dashboard");
  }, []);

  const signOut = useCallback(() => {
    sessionStorage.removeItem(STORAGE_KEY);
    setSession(null);
    setView("login");
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setExpired(true);
      signOut();
    });
    return () => setUnauthorizedHandler(null);
  }, [signOut]);

  function goHome() {
    setView("landing");
    window.scrollTo(0, 0);
  }

  if (view === "landing" && !expired) {
    return <Landing signedIn={Boolean(session)} onContinue={() => setView(session ? "dashboard" : "login")} />;
  }
  if (!session) {
    return <Login onLoggedIn={signIn} expired={expired} onBack={goHome} />;
  }
  return <Dashboard session={session} onHome={goHome} onLogout={signOut} />;
}
