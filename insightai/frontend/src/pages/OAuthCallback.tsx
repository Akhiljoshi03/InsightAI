// Redeem the short-lived HttpOnly ticket once, including under React StrictMode.
import { useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { useAuthStore } from "../store/authStore";

export default function OAuthCallback() {
  const navigate = useNavigate();
  const setTokens = useAuthStore((s) => s.setTokens);

  const started = useRef(false);
  useEffect(() => {
    if (started.current) return;
    started.current = true;
    api.post("/api/auth/google/exchange", {}, { withCredentials: true })
      .then(({ data }) => {
        setTokens(data.access_token, data.refresh_token, data.user);
        navigate("/dashboard", { replace: true });
      })
      .catch(() => navigate("/login", { replace: true }));
  }, [navigate, setTokens]);

  return <div className="min-h-screen flex items-center justify-center text-white bg-bg text-sm">Signing you in…</div>;
}
