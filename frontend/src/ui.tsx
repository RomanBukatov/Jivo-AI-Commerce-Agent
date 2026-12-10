import { useState, type ReactNode } from "react";
import {
  Activity,
  ArrowLeft,
  ArrowRight,
  Bot,
  ChevronDown,
  Clock3,
  GitBranch,
  MessageCircle,
  Radio,
  UserRound,
} from "lucide-react";
import { date, statusNames, toolNames, type Message, type Trace } from "./api";

export const mobileLayout = "(width < 1024px)";

export function Brand() {
  return (
    <div className="brand">
      <span className="mark">
        <Radio size={25} />
      </span>
      <span>
        Jivo AI<small>Commerce Agent</small>
      </span>
    </div>
  );
}
export function Wait({ error }: { error?: string }) {
  return (
    <div className="empty" role="status">
      {error || "Загружаем данные…"}
    </div>
  );
}
export function Empty({ children }: { children: ReactNode }) {
  return (
    <div className="empty">
      <MessageCircle />
      {children}
    </div>
  );
}
export function Status({ value }: { value: string }) {
  return (
    <span className={"status " + value}>
      <i />
      {statusNames[value] || value}
    </span>
  );
}
export function Tech({ data }: { data: unknown }) {
  return (
    <details className="technical">
      <summary>Технические данные</summary>
      <pre>{JSON.stringify(data, null, 2)}</pre>
    </details>
  );
}
export function TraceView({ calls }: { calls: Trace[] }) {
  return (
    calls.length > 0 && (
      <details className="trace">
        <summary>
          <GitBranch size={15} /> Вызовы инструментов · {calls.length}
          <ChevronDown size={14} />
        </summary>
        {calls.map((t, i) => (
          <div className="trace-item" key={i}>
            <strong>
              {i + 1}. {toolNames[t.name] || "Инструмент"}
            </strong>
            <Tech data={t} />
          </div>
        ))}
      </details>
    )
  );
}

function MessageText({ text }: { text: string }) {
  const plain = text
    .replace(/^ {0,3}#{1,6}[ \t]+/gm, "")
    .replace(/\[([^\]\n]+)\]\((https?:\/\/(?:[^\s()]|\([^\s()]*\))+)\)/g,
      (_, label: string, url: string) => label.trim() === url ? url : `${label} (${url})`)
    .replace(/(\*\*|__|`)([^\n]+?)\1/g, "$2");
  const parts = plain.split(/(https:\/\/[^\s<>"`]+)/g);
  return (
    <p>{parts.map((part, index) => {
      if (index % 2 === 0) return part.replace(/\*\*|__|`/g, "");
      let url = part.replace(/[.,!?;:…]+$/, "");
      for (const [open, close] of [["(", ")"], ["[", "]"], ["{", "}"]]) {
        const count = (character: string) => url.split(character).length - 1;
        while (url.endsWith(close) && count(close) > count(open)) url = url.slice(0, -1);
      }
      return (
        <span key={index}>
          <a href={url} target="_blank" rel="noopener noreferrer">{url}</a>
          {part.slice(url.length)}
        </span>
      );
    })}</p>
  );
}

export function Bubble({ m }: { m: Message }) {
  const bot = m.role === "assistant";
  return (
    <article className={"bubble " + (bot ? "bot" : "user")}>
      <header>
        {bot ? <Bot size={16} /> : <UserRound size={16} />}
        <b>{bot ? "Ассистент" : m.role === "system" ? "Система" : "Клиент"}</b>
        {m.created_at && <small>{date(m.created_at)}</small>}
      </header>
      <MessageText text={m.content} />
      {bot && (
        <div className="chips">
          {m.provider_used && (
            <span>
              <Activity size={13} />
              {m.provider_used} · {m.model_used}
            </span>
          )}
          {m.latency_ms != null && (
            <span>
              <Clock3 size={13} />
              {m.latency_ms} мс
            </span>
          )}
          {m.escalated && <Status value="escalated" />}
        </div>
      )}
      <TraceView calls={m.tool_calls_json} />
    </article>
  );
}
export function Pager({
  page,
  set,
  more,
}: {
  page: number;
  set: (p: number) => void;
  more: boolean;
}) {
  return (
    <div className="pager">
      <button
        aria-label="Предыдущая страница"
        disabled={!page}
        onClick={() => set(page - 1)}
      >
        <ArrowLeft size={16} />
      </button>
      Страница {page + 1}
      <button
        aria-label="Следующая страница"
        disabled={!more}
        onClick={() => set(page + 1)}
      >
        <ArrowRight size={16} />
      </button>
    </div>
  );
}
export function Toggle({
  on,
  set,
  label,
}: {
  on: boolean;
  set: (v: boolean) => void;
  label: string;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      className="toggle-label"
      onClick={() => set(!on)}
    >
      <span className={"toggle " + (on ? "on" : "")} />
      {label}
    </button>
  );
}
export function useAction() {
  const [busy, setBusy] = useState(false),
    [notice, setNotice] = useState("");
  async function run(fn: () => Promise<string | void>) {
    setBusy(true);
    setNotice("");
    try {
      setNotice((await fn()) || "");
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return { busy, notice, run };
}
export function Note({ text }: { text: string }) {
  return text ? (
    <p className="notice" role="status">
      {text}
    </p>
  ) : null;
}
