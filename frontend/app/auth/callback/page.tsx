"use client";
import {useEffect, useState} from "react";
import {API, setToken} from "@/lib/api";

/** AzuraCast plugin -> here with #ticket=...; exchange it for a session. */
export default function AuthCallback() {
  const [error, setError] = useState("");
  useEffect(() => {
    const ticket = new URLSearchParams(window.location.hash.slice(1)).get("ticket") || "";
    window.history.replaceState(null, "", window.location.pathname); // drop the ticket from the address bar
    if (!ticket) { setError("No sign-in ticket was received from AzuraCast."); return; }
    (async () => {
      const r = await fetch(`${API}/auth/azuracast/`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({ticket})});
      const data = await r.json().catch(() => ({}));
      if (!r.ok) { setError(data.detail || "Sign-in failed."); return; }
      setToken(data.token);
      window.location.replace("/");
    })();
  }, []);
  return <div className="grid min-h-[80vh] place-items-center">
    <div className="card w-full max-w-sm text-center">
      {error ? <><p className="text-amber">{error}</p><a className="btn mt-4 inline-block" href="/login">Try again</a></> : <p className="text-slate-400">Signing you in…</p>}
    </div>
  </div>;
}
