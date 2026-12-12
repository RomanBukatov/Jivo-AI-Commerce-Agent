import { useEffect, useState } from "react";

export type Trace = { name: string; arguments: unknown; result: unknown };
export type Chat = {
  id: number;
  client_name: string | null;
  source: string;
  status: string;
  handed_off: boolean;
  updated_at: string;
};
export type Message = {
  id: number;
  role: string;
  content: string;
  provider_used?: string;
  model_used?: string;
  latency_ms?: number;
  tool_calls_json: Trace[];
  escalated: boolean;
  created_at?: string;
};
export type Dashboard = {
  total_conversations: number;
  autonomy_percent: number;
  average_latency_ms: number;
  top_tools: Record<string, number>;
  integration_health: Checks;
  checked_at: string | null;
  provider_health: { id: number; name: string; health: string }[];
};
export type Checks = Record<string, { ok: boolean }>;
export type Provider = {
  id?: number;
  name: string;
  provider_type: string;
  base_url: string;
  api_key: string;
  model: string;
  priority: number;
  enabled: boolean;
  timeout_seconds: number;
  max_tokens: number;
};
export type Settings = {
  system_prompt: string;
  knowledge_base: string;
  ignored_message_patterns: string[];
  max_bot_replies_per_session: number;
  temperature: number;
  history_limit: number;
  bot_enabled: boolean;
  escalation_enabled: boolean;
  [key: string]: string | number | boolean | string[];
};
export type Log = {
  id: number;
  event: string;
  level: string;
  details: unknown;
  created_at: string;
};
export const names: Record<string, string> = {
  jivo: "JivoChat",
  cscart: "CS-Cart",
  retailcrm: "RetailCRM",
  cdek: "СДЭК",
};
export const toolNames: Record<string, string> = {
  search_catalog: "Поиск в каталоге",
  get_product_instruction: "Карточка товара",
  find_product_analogs: "Подбор аналогов",
  get_order_status: "Статус заказа",
  track_cdek: "Отслеживание СДЭК",
  transfer_to_operator: "Перевод оператору",
};
export const statusNames: Record<string, string> = {
  active: "Активен",
  escalated: "Передан оператору",
  operator_joined: "Оператор подключился",
  waiting_operator: "Ожидает оператора",
  closed: "Закрыт",
};
export const date = (s: string) =>
  new Date(s).toLocaleString("ru-RU", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
export const chatName = (c: Chat) =>
  c.client_name || (c.source === "jivo" ? "Клиент" : "Песочница") + " №" + c.id;
export const tokenKey = "commerce.access";
const validationMessages = new Map([
  ["ignored_message_patterns", "Проверьте шаблоны автоматических сообщений"],
  ["max_bot_replies_per_session", "Лимит ответов должен быть от 0 до 50"],
  ["knowledge_base", "База знаний превышает допустимый размер"],
  ["system_prompt", "Проверьте системный промпт"],
]);
export class ApiError extends Error {
  constructor(public status: number, validationMessage?: string) {
    super(
      status === 401
        ? "Проверьте ключ доступа."
        : status === 409
          ? "Обновите страницу перед изменением статуса бота."
        : status === 422
          ? validationMessage ?? "Проверьте заполненные поля."
          : status === 424
            ? "Провайдер не вернул список моделей. Проверьте сохранённый адрес и ключ доступа."
          : "Сервис временно недоступен. Попробуйте ещё раз.",
    );
  }
}
export async function api<T>(
  path: string,
  method = "GET",
  body?: unknown,
  key?: string,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch("/api/v1" + path, {
      method,
      headers: {
        Authorization:
          "Bearer " + (key ?? localStorage.getItem(tokenKey) ?? ""),
        "Content-Type": "application/json",
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0);
  }
  if (!response.ok) {
    if (key === undefined && [401, 502, 503, 504].includes(response.status))
      window.dispatchEvent(
        new CustomEvent("api-failure", { detail: response.status }),
      );
    if (response.status === 422) {
      const data = await response.json().catch(() => null);
      const loc = data?.detail?.[0]?.loc;
      const field = Array.isArray(loc)
        ? loc.find((part) => typeof part === "string" && validationMessages.has(part))
        : undefined;
      throw new ApiError(response.status, validationMessages.get(field));
    }
    throw new ApiError(response.status);
  }
  return response.json();
}
export function useData<T>(path: string, refresh = 0) {
  const [retries, retry] = useState(0);
  useEffect(() => {
    const recovered = () => retry(n => n + 1);
    window.addEventListener("api-recovered", recovered);
    return () => window.removeEventListener("api-recovered", recovered);
  }, []);
  const [state, set] = useState<{ path: string; data?: T; error?: string }>({
    path,
  });
  useEffect(() => {
    let current = true;
    set((prev) => (prev.path === path ? { path, data: prev.data } : { path }));
    api<T>(path)
      .then((data) => {
        if (current) set({ path, data });
      })
      .catch((e) => {
        if (current) set(prev => ({path, data: prev.path === path ? prev.data : undefined, error:e.message}));
      });
    return () => {
      current = false;
    };
  }, [path, refresh, retries]);
  return state.path === path ? state : { path };
}
