import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Activity,
  ArrowLeft,
  ArrowRight,
  Bot,
  Boxes,
  Clock3,
  FlaskConical,
  GitBranch,
  Headphones,
  MessageCircle,
  MessagesSquare,
  PackageSearch,
  Plus,
  RefreshCw,
  Search,
  Send,
  Sparkles,
  Trash2,
  Truck,
} from "lucide-react";
import {
  api,
  chatName,
  date,
  names,
  toolNames,
  useData,
  type Chat,
  type Dashboard,
  type Log,
  type Message,
  type Trace,
} from "./api";
import {
  Bubble,
  Empty,
  Note,
  Pager,
  Status,
  Tech,
  Wait,
  mobileLayout,
  useAction,
} from "./ui";

function useClock(ms: number) {
  const [tick, set] = useState(0);
  useEffect(() => {
    const id = setInterval(() => {
      if (!document.hidden) set((v) => v + 1);
    }, ms);
    return () => clearInterval(id);
  }, [ms]);
  return [tick, () => set((v) => v + 1)] as const;
}
export function Overview({ openChat }: { openChat: (id: number) => void }) {
  const [tick, refresh] = useClock(30000),
    data = useData<Dashboard>("/dashboard", tick),
    recent = useData<Chat[]>("/conversations?limit=5", tick);
  const d = data.data;
  if (!d) return <Wait error={data.error} />;
  const tools = Object.entries(d.top_tools),
    total = tools.reduce((s, [, v]) => s + v, 0);
  const metrics = [
    ["Всего диалогов", d.total_conversations, MessagesSquare, "violet"],
    ["Автономные ответы", d.autonomy_percent + " %", Sparkles, "green"],
    ["Среднее время ответа", d.average_latency_ms + " мс", Clock3, "blue"],
    ["Вызовов инструментов", total, GitBranch, "amber"],
  ] as const;
  const services = [
    ...Object.entries(names).map(([k, name]) => ({
      name,
      health: d.integration_health[k]
        ? d.integration_health[k].ok
          ? "ok"
          : "error"
        : "unknown",
    })),
    ...d.provider_health,
  ];
  return (
    <>
      <div className="page-head">
        <div>
          <div className="date-line">
            {new Date().toLocaleDateString("ru-RU", {
              weekday: "long",
              day: "numeric",
              month: "long",
            })}
          </div>
          <h1>Обзор работы</h1>
        </div>
        <button onClick={refresh}>
          <RefreshCw size={15} />
          Обновить
        </button>
      </div>
      <div className="metrics">
        {metrics.map(([label, value, Icon, color]) => (
          <article key={label} className={"metric " + color}>
            <div className="metric-icon">
              <Icon size={20} />
            </div>
            <span>{label}</span>
            <strong>{value}</strong>
          </article>
        ))}
      </div>
      <div className="overview-grid">
        <section className="panel chats-panel">
          <div className="panel-head">
            <h2>Последние диалоги</h2>
            <MessagesSquare size={19} />
          </div>
          {!recent.data ? (
            <Wait error={recent.error} />
          ) : !recent.data.length ? (
            <Empty>Диалоги появятся после первого сообщения</Empty>
          ) : (
            recent.data.map((c) => (
              <button
                className="chat-row"
                key={c.id}
                onClick={() => openChat(c.id)}
              >
                <span
                  className={
                    "round " + (c.source === "jivo" ? "green" : "violet")
                  }
                >
                  {c.source === "jivo" ? <MessageCircle /> : <FlaskConical />}
                </span>
                <span className="row-title">
                  <b>{chatName(c)}</b>
                  <small>{date(c.updated_at)}</small>
                </span>
                <Status value={c.status} />
                <ArrowRight size={15} />
              </button>
            ))
          )}
        </section>
        <section className="panel">
          <div className="panel-head">
            <h2>Инструменты</h2>
            <Boxes size={19} />
          </div>
          {tools.length ? (
            tools.map(([k, v]) => (
              <div className="bar-row" key={k}>
                <div>
                  {toolNames[k] || k}
                  <b>{v}</b>
                </div>
                <progress value={v} max={Math.max(...tools.map((t) => t[1]))} />
              </div>
            ))
          ) : (
            <Empty>Вызовов пока нет</Empty>
          )}
        </section>
        <section className="panel system-panel">
          <div className="panel-head">
            <h2>Состояние системы</h2>
            <Activity size={19} />
          </div>
          <small>
            {d.checked_at
              ? "Подключения проверены " + date(d.checked_at)
              : "Проверка подключений доступна в разделе «Интеграции»"}
          </small>
          <div className="system-grid">
            {services.map((s, i) => (
              <div key={i}>
                <b>{s.name}</b>
                <span className={"signal " + s.health}>
                  <i />
                  {s.health === "ok"
                    ? "На связи"
                    : s.health === "error"
                      ? "Требует внимания"
                      : "Нет проверки"}
                </span>
              </div>
            ))}
          </div>
        </section>
      </div>
    </>
  );
}

const hints = [
  ["Проверить наличие и цену", PackageSearch],
  ["Узнать аналоги препарата", Boxes],
  ["Статус заказа и трек СДЭК", Truck],
  ["Позвать оператора", Headphones],
] as const;
export function Playground() {
  const [session, setSession] = useState(""),
    [messages, setMessages] = useState<Message[]>([]),
    [input, setInput] = useState(""),
    [closed, setClosed] = useState(false);
  const action = useAction(),
    thread = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = thread.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);
  function resetChat() {
    setMessages([]);
    setSession("");
    setClosed(false);
    setInput("");
  }
  function send(value: string) {
    if (!value.trim() || action.busy || closed) return;
    setInput("");
    setMessages((m) => [
      ...m,
      {
        id: m.length,
        role: "user",
        content: value,
        escalated: false,
        tool_calls_json: [],
      },
    ]);
    void action.run(async () => {
      const res = await api<{
        session_id: string;
        reply: string | null;
        status: string;
        provider_used: string;
        model_used: string;
        latency_ms: number;
        tool_calls: Trace[];
      }>("/playground/chat", "POST", {
        message: value,
        ...(session ? { session_id: session } : {}),
      });
      setSession(res.session_id);
      setClosed(res.status !== "active");
      if (!res.reply) return "Ассистент приостановлен.";
      setMessages((m) => [
        ...m,
        {
          id: m.length,
          role: "assistant",
          content: res.reply!,
          provider_used: res.provider_used,
          model_used: res.model_used,
          latency_ms: res.latency_ms,
          tool_calls_json: res.tool_calls,
          escalated: res.status === "escalated",
        },
      ]);
    });
  }
  return (
    <>
      <div className="page-head playground-head">
        <h1>Песочница чата</h1>
        <div className="toolbar" role="group" aria-label="Действия песочницы">
          <button
            disabled={action.busy}
            onClick={() => {
              resetChat();
              void action.run(async () => {});
            }}
          >
            <Plus size={16} />
            Новый диалог
          </button>
          <button disabled={action.busy} aria-label="Очистить историю песочницы" onClick={() => {
            if (!window.confirm("Удалить все тестовые диалоги песочницы?")) return;
            void action.run(async () => {
              const result = await api<{ deleted: number }>("/playground/conversations", "DELETE");
              resetChat();
              return `Удалено тестовых диалогов — ${result.deleted}.`;
            });
          }}>
            <Trash2 size={16} />
            <span>Очистить<span className="clear-label"> историю песочницы</span></span>
          </button>
        </div>
      </div>
      <section className="panel chatbox">
        <div className="thread" ref={thread}>
          {!messages.length && (
            <div className="welcome">
              <span className="assistant-orb">
                <Bot size={32} />
              </span>
              <h2>О чём спросим ассистента?</h2>
              <div className="hints">
                {hints.map(([v, Icon]) => (
                  <button key={v} onClick={() => send(v)}>
                    <Icon size={17} />
                    {v}
                    <ArrowRight size={14} />
                  </button>
                ))}
              </div>
            </div>
          )}
          {messages.map((m) => (
            <Bubble m={m} key={m.id} />
          ))}
          {action.busy && <p className="notice">Ассистент готовит ответ…</p>}
        </div>
        <Note text={action.notice} />
        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault();
            send(input);
          }}
        >
          <input
            aria-label="Сообщение"
            placeholder={
              closed ? "Диалог передан оператору" : "Напишите сообщение…"
            }
            value={input}
            onChange={(e) => setInput(e.target.value)}
            disabled={closed}
          />
          <button
            className="primary"
            aria-label="Отправить"
            disabled={closed || action.busy || !input.trim()}
          >
            <Send size={18} />
          </button>
        </form>
      </section>
    </>
  );
}

export function Conversations({
  selected: id,
  selectChat: setId,
}: {
  selected: number | null;
  selectChat: (id: number | null) => void;
}) {
  const [filter, setFilter] = useState(""),
    [q, setQ] = useState(""),
    [page, setPage] = useState(0);
  const listPosition = useRef(0),
    selectedButton = useRef<HTMLButtonElement | null>(null),
    backButton = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    if (!window.matchMedia(mobileLayout).matches) return;
    if (id != null) {
      window.scrollTo(0, 0);
      backButton.current?.focus({ preventScroll: true });
    } else if (selectedButton.current) {
      window.scrollTo(0, listPosition.current);
      selectedButton.current.focus({ preventScroll: true });
      selectedButton.current = null;
    }
  }, [id]);
  const [tick] = useClock(15000),
    params = new URLSearchParams({ q, limit: "21", offset: String(page * 20) });
  if (filter === "operator") params.set("handed_off", "true");
  else params.set("source", filter);
  const list = useData<Chat[]>("/conversations?" + params, tick);
  return (
    <>
      <div className="page-head conversations-head">
        <h1>Диалоги</h1>
      </div>
      <div className={id == null ? "messenger" : "messenger has-transcript"}>
        <section className="panel conversation-list" aria-label="Список диалогов">
          <label className="search">
            <Search size={16} />
            <input
              placeholder="Найти диалог"
              aria-label="Найти диалог"
              value={q}
              onChange={(e) => {
                setQ(e.target.value);
                setPage(0);
                setId(null);
              }}
            />
          </label>
          <select
            aria-label="Фильтр диалогов"
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value);
              setPage(0);
              setId(null);
            }}
          >
            {[
              ["", "Все диалоги"],
              ["jivo", "JivoChat"],
              ["playground", "Песочница"],
              ["operator", "Переведены оператору"],
            ].map(([v, n]) => (
              <option key={v} value={v}>
                {n}
              </option>
            ))}
          </select>
          {!list.data ? (
            <Wait error={list.error} />
          ) : !list.data.length ? (
            <Empty>Диалогов не найдено</Empty>
          ) : (
            list.data.slice(0, 20).map((c) => (
              <button
                className={"list-chat " + (id === c.id ? "chosen" : "")}
                key={c.id}
                onClick={(e) => {
                  selectedButton.current = e.currentTarget;
                  listPosition.current = window.scrollY;
                  setId(c.id);
                }}
              >
                <b>{chatName(c)}</b>
                <small>
                  {c.source === "jivo" ? "JivoChat" : "Песочница"} ·{" "}
                  {date(c.updated_at)}
                </small>
                <Status value={c.status} />
              </button>
            ))
          )}
          <Pager
            page={page}
            set={setPage}
            more={(list.data?.length || 0) > 20}
          />
        </section>
        <section className="panel conversation-detail" aria-label="Переписка">
          <div className="conversation-back">
            <button ref={backButton} onClick={() => setId(null)}>
              <ArrowLeft size={18} /> Все диалоги
            </button>
          </div>
          {id != null ? (
            <Transcript id={id} tick={tick} />
          ) : (
            <Empty>Выберите диалог для просмотра переписки</Empty>
          )}
        </section>
      </div>
    </>
  );
}
function Transcript({ id, tick }: { id: number; tick: number }) {
  const state = useData<Chat & { messages: Message[] }>(
    "/conversations/" + id,
    tick,
  );
  if (!state.data) return <Wait error={state.error} />;
  const c = state.data;
  return (
    <>
      <div className="panel-head">
        <h2>{chatName(c)}</h2>
        <Status value={c.status} />
      </div>
      <div className="thread">
        {c.messages.map((m) => (
          <Bubble key={m.id} m={m} />
        ))}
      </div>
      {c.handed_off && !c.messages.some((m) => m.escalated) && (
        <p className="notice">К диалогу подключился оператор</p>
      )}
    </>
  );
}

const events: Record<string, string> = {
  "jivo.delivery_ok": "JivoChat принял запрос",
  "provider.failure": "Ошибка нейросети",
  "settings.updated": "Настройки обновлены",
  "providers.updated": "Список нейросетей изменён",
  "integrations.checked": "Подключения проверены",
  "worker.failure": "Ошибка обработки",
  "jivo.delivery_failed": "Ошибка отправки в JivoChat",
};
export function Logs() {
  const [level, setLevel] = useState(""),
    [source, setSource] = useState(""),
    [q, setQ] = useState(""),
    [page, setPage] = useState(0);
  const [tick] = useClock(20000),
    match = Object.entries(events).find(
      ([, name]) => q.trim() && name.toLowerCase().includes(q.toLowerCase()),
    );
  const params = new URLSearchParams({
    level,
    source,
    q: match ? match[0] : q,
    limit: "21",
    offset: String(page * 20),
  });
  const list = useData<Log[]>("/logs?" + params, tick);
  return (
    <>
      <div className="page-head">
        <h1>Журнал событий</h1>
      </div>
      <section className="panel">
        <div className="filters">
          <label className="search">
            <Search size={16} />
            <input
              aria-label="Поиск событий"
              placeholder="Найти событие"
              value={q}
              onChange={(e) => {
                setQ(e.target.value);
                setPage(0);
              }}
            />
          </label>
          <select
            aria-label="Уровень"
            value={level}
            onChange={(e) => {
              setLevel(e.target.value);
              setPage(0);
            }}
          >
            {[
              ["", "Все уровни"],
              ["info", "Информация"],
              ["warning", "Предупреждение"],
              ["error", "Ошибка"],
            ].map(([v, n]) => (
              <option key={v} value={v}>
                {n}
              </option>
            ))}
          </select>
          <select
            aria-label="Источник"
            value={source}
            onChange={(e) => {
              setSource(e.target.value);
              setPage(0);
            }}
          >
            {[
              ["", "Все источники"],
              ["jivo", "JivoChat"],
              ["provider", "Ответы нейросетей"],
              ["providers", "Настройка нейросетей"],
              ["settings", "Настройки"],
              ["integrations", "Подключения"],
              ["worker", "Обработка сообщений"],
            ].map(([v, n]) => (
              <option key={v} value={v}>
                {n}
              </option>
            ))}
          </select>
        </div>
        {!list.data ? (
          <Wait error={list.error} />
        ) : !list.data.length ? (
          <Empty>Подходящих событий нет</Empty>
        ) : (
          list.data.slice(0, 20).map((l) => (
            <article className="log-row" key={l.id}>
              <div>
                <span className={"level " + l.level}>
                  {(
                    {
                      info: "Информация",
                      warning: "Предупреждение",
                      error: "Ошибка",
                    } as Record<string, string>
                  )[l.level] || "Событие"}
                </span>
                <small>{date(l.created_at)}</small>
              </div>
              <strong>{events[l.event] || "Системное событие"}</strong>
              <Tech data={{ event: l.event, details: l.details }} />
            </article>
          ))
        )}
        <Pager page={page} set={setPage} more={(list.data?.length || 0) > 20} />
      </section>
    </>
  );
}
