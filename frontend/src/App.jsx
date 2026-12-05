import { useCallback, useEffect, useState } from "react";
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

  const signIn = useCallback((data) => {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(data));
    setExpired(false);
    setSession(data);
  }, []);

  const signOut = useCallback(() => {
    sessionStorage.removeItem(STORAGE_KEY);
    setSession(null);
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      setExpired(true);
      signOut();
    });
    return () => setUnauthorizedHandler(null);
  }, [signOut]);

  if (!session) {
    return <Login onLoggedIn={signIn} expired={expired} />;
  }

  return <Dashboard session={session} onLogout={signOut} />;
}
