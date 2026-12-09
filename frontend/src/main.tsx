import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  ArrowRight,
  ChevronRight,
  ClipboardList,
  Command,
  FlaskConical,
  KeyRound,
  LayoutDashboard,
  LogOut,
  Menu,
  MessagesSquare,
  Moon,
  Network,
  PanelLeftClose,
  Plug,
  RefreshCw,
  Sun,
  X,
} from "lucide-react";
import { api, ApiError, tokenKey } from "./api";
import { Brand, Note } from "./ui";
import { Overview, Playground, Conversations, Logs } from "./screens";
import { Integrations, Models } from "./settings";
import "./style.css";

const sections = [
  ["Обзор", LayoutDashboard],
  ["Песочница", FlaskConical],
  ["Диалоги", MessagesSquare],
  ["Нейросети и промпт", Network],
  ["Интеграции", Plug],
  ["Журнал событий", ClipboardList],
] as const;
const slugs = [
  "overview",
  "playground",
  "conversations",
  "models",
  "integrations",
  "logs",
];
function route() {
  return Math.max(0, slugs.indexOf(location.hash.slice(1)));
}
function App() {
  const [theme, setTheme] = useState(
      localStorage.getItem("commerce.theme") || "light",
    ),
    [page, setPage] = useState(route),
    [drawer, setDrawer] = useState(false);
  const [ready, setReady] = useState(false),
    [key, setKey] = useState(localStorage.getItem(tokenKey) || ""),
    [busy, setBusy] = useState(false),
    [failure, setFailure] = useState(false),
    [note, setNote] = useState(""),
    [chat, setChat] = useState<number | null>(null);
  function logout() {
    localStorage.removeItem(tokenKey);
    setReady(false);
    setFailure(false);
    setKey("");
    setDrawer(false);
    setChat(null);
  }
  async function login(candidate: string) {
    setBusy(true);
    setNote("");
    try {
      await api("/dashboard", "GET", undefined, candidate);
      localStorage.setItem(tokenKey, candidate);
      setFailure(false);
      setReady(true);
      window.dispatchEvent(new Event("api-recovered"));
    } catch (e) {
      const denied = e instanceof ApiError && e.status === 401;
      setFailure(!denied);
      if (denied) {
        logout();
        setNote("Ключ не подошёл. Проверьте его и попробуйте снова.");
      }
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    const saved = localStorage.getItem(tokenKey);
    if (saved) void login(saved);
    const fail = (e: Event) => {
      if ((e as CustomEvent).detail === 401) logout();
      else setFailure(true);
    };
    const hash = () => {
      setPage(route());
      setDrawer(false);
    };
    window.addEventListener("api-failure", fail);
    window.addEventListener("hashchange", hash);
    return () => {
      window.removeEventListener("api-failure", fail);
      window.removeEventListener("hashchange", hash);
    };
  }, []);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("commerce.theme", theme);
  }, [theme]);
  useEffect(() => {
    function esc(e: KeyboardEvent) {
      if (e.key === "Escape") setDrawer(false);
    }
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, []);
  const themeButton = (
    <button
      className="icon-btn"
      aria-label={theme === "dark" ? "Светлая тема" : "Тёмная тема"}
      onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
    >
      {theme === "dark" ? <Sun /> : <Moon />}
    </button>
  );
  function go(i: number) {
    location.hash = slugs[i];
    setPage(i);
    setDrawer(false);
  }
  if (!ready)
    return (
      <main className="entry">
        <div className="entry-top">
          <Brand />
          {themeButton}
        </div>
        <form
          className="entry-card"
          onSubmit={(e) => {
            e.preventDefault();
            void login(key.trim());
          }}
        >
          <div className="entry-art" aria-hidden="true">
            <i />
            <i />
            <i />
            <span>
              <Command size={36} />
            </span>
          </div>
          <div className="entry-body">
            <h1>{failure ? "Связь прервана" : "Вход в панель"}</h1>
            <p>
              {failure
                ? "Проверьте доступность сервиса и повторите подключение."
                : "Управляйте диалогами и настройками ассистента."}
            </p>
            {!failure && (
              <label>
                Ключ доступа
                <div className="key-input">
                  <KeyRound size={18} />
                  <input
                    autoComplete="current-password"
                    required
                    type="password"
                    value={key}
                    onChange={(e) => setKey(e.target.value)}
                    placeholder="Введите ключ доступа"
                  />
                </div>
              </label>
            )}
            <Note text={note} />
            <button className="primary" disabled={busy || !key.trim()}>
              {busy
                ? "Подключаемся…"
                : failure
                  ? "Повторить"
                  : "Войти в панель"}
              <ArrowRight size={17} />
            </button>
          </div>
        </form>
      </main>
    );
  const Page = [
    Overview,
    Playground,
    Conversations,
    Models,
    Integrations,
    Logs,
  ][page];
  return (
    <div className="shell">
      {drawer && (
        <button
          className="shade"
          aria-label="Закрыть меню"
          onClick={() => setDrawer(false)}
        />
      )}
      <aside className={drawer ? "open" : ""}>
        <Brand />
        <button
          className="drawer-close"
          aria-label="Закрыть меню"
          onClick={() => setDrawer(false)}
        >
          <X />
        </button>
        <nav>
          {sections.map(([name, Icon], i) => (
            <button
              key={name}
              className={page === i ? "selected" : ""}
              onClick={() => go(i)}
            >
              <Icon size={19} />
              {name}
              {page === i && <ChevronRight size={15} />}
            </button>
          ))}
        </nav>
        <div className="side-foot">
          <div className="avatar">А</div>
          <div>
            Администратор<small>Панель управления</small>
          </div>
          <button aria-label="Выйти" onClick={logout}>
            <LogOut size={18} />
          </button>
        </div>
      </aside>
      <main className="workspace">
        <header className="top">
          <button
            className="hamburger"
            aria-label="Открыть меню"
            onClick={() => setDrawer(true)}
          >
            <Menu />
          </button>
          <PanelLeftClose size={17} className="desktop-icon" />
          <span>Рабочее пространство</span>
          <ChevronRight size={13} />
          <strong>{sections[page][0]}</strong>
          <div className="spacer" />
          {themeButton}
        </header>
        <div className="content">
          <Page
            selected={chat}
            openChat={(id: number) => {
              setChat(id);
              go(2);
            }}
          />
        </div>
      </main>
      {failure && (
        <div className="overlay">
          <div className="panel">
            <Activity />
            <h2>Сервис временно недоступен</h2>
            <p>Введённые данные сохранены в форме.</p>
            <button
              className="primary"
              disabled={busy}
              onClick={() => login(key)}
            >
              <RefreshCw size={16} />
              Повторить подключение
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
