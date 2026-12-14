import ReconPage from "@/pages/ReconPage";
import "@/App.css";
import { BrowserRouter, Routes, Route, Navigate, useLocation } from "react-router-dom";
import { Toaster } from "sonner";
import { AuthProvider, useAuth } from "@/context/AuthContext";
import LoginPage from "@/pages/LoginPage";
import AuthCallback from "@/pages/AuthCallback";
import Dashboard from "@/pages/Dashboard";
import BillingPage from "@/pages/BillingPage";
import AdminPage from "@/pages/AdminPage";
import RatingsPage from "@/pages/RatingsPage";
import SupportPage from "@/pages/SupportPage";
import StatsPage from "@/pages/StatsPage";
import SpecialPage from "@/pages/SpecialPage";
import LogsPage from "@/pages/LogsPage";
import ListenPage from "@/pages/ListenPage";
import HelpPage from "@/pages/HelpPage";
import OwnSignalsPage from "@/pages/OwnSignalsPage";
import SignalHistoryPage from "@/pages/SignalHistoryPage";
import ResourcesPage from "@/pages/ResourcesPage";
import AiAnalyticsPage from "@/pages/AiAnalyticsPage";
import { LinkLoginPage, ResetPage } from "@/pages/EmailAuthPages";
import HelpWidget from "@/components/help/HelpWidget";
import HoverHint from "@/components/help/HoverHint";

function Protected({ children, admin }) {
  const { user } = useAuth();
  if (user === null) return <div className="min-h-screen bg-zinc-950 grid place-items-center text-xs font-mono text-zinc-500">ЗАГРУЗКА...</div>;
  if (!user) return <Navigate to="/login" replace />;
  if (admin && !user.is_admin) return <Navigate to="/" replace />;
  return children;
}

function AppRouter() {
  const location = useLocation();
  const { lang, user } = useAuth();
  if (location.hash?.includes("session_id=")) return <AuthCallback />;
  return (
    <>
    {user && <HelpWidget />}
    {user && <HoverHint />}
    <Routes key={lang}>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/reset" element={<ResetPage />} />
      <Route path="/auth/link" element={<LinkLoginPage />} />
      <Route path="/" element={<Protected><Dashboard /></Protected>} />
      <Route path="/billing" element={<Protected><BillingPage /></Protected>} />
      <Route path="/ratings" element={<Protected><RatingsPage /></Protected>} />
      <Route path="/stats" element={<Protected><StatsPage /></Protected>} />
      <Route path="/listen" element={<Protected><ListenPage /></Protected>} />
      <Route path="/recon" element={<Protected><ReconPage /></Protected>} />
      <Route path="/special" element={<Protected><SpecialPage /></Protected>} />
      <Route path="/own" element={<Protected><OwnSignalsPage /></Protected>} />
      <Route path="/history" element={<Protected><SignalHistoryPage /></Protected>} />
      <Route path="/ai-analytics" element={<Protected><AiAnalyticsPage /></Protected>} />
      <Route path="/resources" element={<Protected admin><ResourcesPage /></Protected>} />
      <Route path="/logs" element={<Protected><LogsPage /></Protected>} />
      <Route path="/support" element={<Protected><SupportPage /></Protected>} />
      <Route path="/help" element={<Protected><HelpPage /></Protected>} />
      <Route path="/admin" element={<Protected admin><AdminPage /></Protected>} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
    </>
  );
}

export default function App() {
  return (
    <div className="App dark">
      <Toaster theme="dark" position="top-right" toastOptions={{ style: { borderRadius: 2, background: "#18181b", border: "1px solid #27272a" } }} />
      <BrowserRouter>
        <AuthProvider>
          <AppRouter />
        </AuthProvider>
      </BrowserRouter>
    </div>
  );
}
