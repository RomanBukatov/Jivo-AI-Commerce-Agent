import { useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  Box,
  BrainCircuit,
  Check,
  Copy,
  Database,
  MessageCircle,
  Plus,
  Radio,
  Save,
  Trash2,
  Truck,
  Unplug,
} from "lucide-react";
import {
  api,
  names,
  useData,
  type Checks,
  type Provider,
  type Settings,
} from "./api";
import { Note, Toggle, Wait, useAction } from "./ui";

const fields: Record<string, [string, string, string?][]> = {
  jivo: [
    ["jivo_endpoint_url", "Адрес отправки ответов", "url"],
    ["jivo_bot_token", "Ключ бота", "password"],
  ],
  cscart: [
    ["cscart_url", "Адрес магазина", "url"],
    ["cscart_email", "Электронная почта", "email"],
    ["cscart_api_key", "Ключ доступа", "password"],
  ],
  retailcrm: [
    ["retailcrm_url", "Адрес системы", "url"],
    ["retailcrm_site", "Код магазина"],
    ["retailcrm_api_key", "Ключ доступа", "password"],
  ],
  cdek: [
    ["cdek_url", "Адрес службы доставки", "url"],
    ["cdek_client_id", "Идентификатор приложения"],
    ["cdek_client_secret", "Секрет приложения", "password"],
  ],
};
const icons = [MessageCircle, Box, Database, Truck];
export function Integrations() {
  const s = useData<Settings>("/settings");
  return s.data ? (
    <IntegrationForm initial={s.data} />
  ) : (
    <Wait error={s.error} />
  );
}
function IntegrationForm({ initial }: { initial: Settings }) {
  const [s, set] = useState(initial),
    [saved, setSaved] = useState(initial),
    [checks, setChecks] = useState<Checks>({}),
    action = useAction();
  function edit(k: string, v: string | boolean) {
    set({ ...s, [k]: v });
    setChecks({});
  }
  const webhook = location.origin + "/webhooks/jivo";
  async function copy() {
    if (navigator.clipboard && window.isSecureContext)
      await navigator.clipboard.writeText(webhook);
    else {
      const el = document.createElement("textarea");
      el.value = webhook;
      document.body.appendChild(el);
      el.select();
      const ok = document.execCommand("copy");
      el.remove();
      if (!ok) throw Error("Выделите и скопируйте адрес вручную.");
    }
    return "Адрес скопирован. Добавьте согласованный ключ в конец адреса.";
  }
  async function save() {
    const keys = [
      ...Object.values(fields)
        .flat()
        .map((f) => f[0]),
      "bot_enabled",
      "escalation_enabled",
    ];
    const changes = keys.filter((key) => s[key] !== saved[key]);
    if (!changes.length) return;
    const result = await api<Settings>("/settings", "PATCH",
      Object.fromEntries(changes.map((key) => [key, s[key]])),
    );
    set(result);
    setSaved(result);
    setChecks({});
  }
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        void action.run(async () => {
          await save();
          return "Настройки сохранены.";
        });
      }}
    >
      <div className="page-head">
        <h1>Интеграции</h1>
        <button className="primary" disabled={action.busy}>
          <Save size={16} />
          Сохранить
        </button>
      </div>
      <fieldset disabled={action.busy}>
        <div className="panel switches">
          <Toggle
            label="Бот активен"
            on={s.bot_enabled}
            set={(v) => edit("bot_enabled", v)}
          />
          <Toggle
            label="Перевод на оператора"
            on={s.escalation_enabled}
            set={(v) => edit("escalation_enabled", v)}
          />
        </div>
        <div className="cards-grid">
          {Object.entries(fields).map(([k, items], i) => {
            const Icon = icons[i];
            return (
              <section className="panel" key={k}>
                <div className="panel-head">
                  <div className="flex items-center gap-3">
                    <span className="round">
                      <Icon size={20} />
                    </span>
                    <h2>{names[k]}</h2>
                  </div>
                  <span
                    className={
                      "signal " +
                      (checks[k] ? (checks[k].ok ? "ok" : "error") : "unknown")
                    }
                  >
                    <i />
                    {checks[k]
                      ? checks[k].ok
                        ? "На связи"
                        : "Ошибка связи"
                      : "Нет проверки"}
                  </span>
                </div>
                {items.map(([field, label, type]) => (
                  <label key={field}>
                    {label}
                    <input
                      type={type || "text"}
                      autoComplete="off"
                      value={String(s[field] ?? "")}
                      onChange={(e) => edit(field, e.target.value)}
                    />
                  </label>
                ))}
                {k === "jivo" && (
                  <label>
                    Входящий адрес без ключа
                    <div className="copy">
                      <input readOnly value={webhook} />
                      <button
                        type="button"
                        aria-label="Скопировать адрес"
                        onClick={() => action.run(copy)}
                      >
                        <Copy size={16} />
                      </button>
                    </div>
                  </label>
                )}
              </section>
            );
          })}
        </div>
        <button
          type="button"
          onClick={() =>
            action.run(async () => {
              setChecks(
                await api<Checks>("/settings/test-connections", "POST"),
              );
              return "Проверка сохранённых настроек завершена.";
            })
          }
        >
          <Radio size={16} />
          Проверить подключения
        </button>
      </fieldset>
      <Note text={action.notice} />
    </form>
  );
}
const types: Record<string, string> = {
  openai: "OpenAI",
  anthropic: "Anthropic Claude",
  deepseek: "DeepSeek",
  qwen: "Qwen",
  glm: "GLM",
  openai_compatible: "Совместимый API",
};
const providerDefaults: Record<string, { model: string; base_url: string }> = {
  openai: { model: "gpt-6-luna", base_url: "https://api.openai.com/v1" },
  anthropic: { model: "claude-haiku-5-5", base_url: "https://api.anthropic.com/v1" },
  glm: { model: "glm-5.3-flash", base_url: "https://open.bigmodel.cn/api/paas/v4" },
  deepseek: { model: "deepseek-flash", base_url: "https://api.deepseek.com/v1" },
  qwen: { model: "qwen3.7-flash", base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1" },
};
export function Models() {
  const s = useData<Settings>("/settings"),
    p = useData<Provider[]>("/providers");
  return s.data && p.data ? (
    <>
      <div className="page-head">
        <h1>Нейросети и промпт</h1>
      </div>
      <ProviderForm initial={p.data} />
      <Prompt initial={s.data} />
    </>
  ) : (
    <Wait error={s.error || p.error} />
  );
}
function ProviderForm({ initial }: { initial: Provider[] }) {
  const [rows, setRows] = useState(initial),
    [savedRows, setSavedRows] = useState(initial),
    [kind, setKind] = useState("openai"),
    [health, setHealth] = useState<Record<number, string>>({}),
    [models, setModels] = useState<Record<number, { list: string[]; manual?: boolean }>>({}),
    action = useAction();
  function change(i: number, patch: Partial<Provider>) {
    setRows(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  }
  function move(i: number, delta: number) {
    const next = [...rows];
    [next[i], next[i + delta]] = [next[i + delta], next[i]];
    setRows(next);
  }
  async function save() {
    const saved = await api<Provider[]>(
      "/providers",
      "PUT",
      rows.map((p, i) => ({ ...p, priority: i + 1 })),
    );
    setModels((previous) => Object.fromEntries(Object.entries(previous).filter(([id]) => {
      const before = savedRows.find((row) => row.id === Number(id));
      const after = rows.find((row) => row.id === Number(id));
      return before && after && before.base_url === after.base_url && before.api_key === after.api_key;
    })));
    setSavedRows(saved);
    setRows(saved);
    return saved;
  }
  return (
    <form
      className="provider-form"
      onSubmit={(e) => {
        e.preventDefault();
        void action.run(async () => {
          await save();
          return "Цепочка сохранена.";
        });
      }}
    >
      <fieldset disabled={action.busy}>
        <div className="panel">
          <div className="panel-head">
            <h2>Очередь нейросетей</h2>
            <BrainCircuit size={20} />
          </div>
          <p className="muted">
            Если нейросеть недоступна, ассистент обращается к следующей
            включённой модели.
          </p>
          <div className="chain">
            {rows.map((p, i) => (
              <span key={i}>
                {i > 0 && " → "}
                <b>{i + 1}</b> {p.name}
              </span>
            ))}
          </div>
          <div className="toolbar">
            <select
              aria-label="Тип новой нейросети"
              value={kind}
              onChange={(e) => setKind(e.target.value)}
            >
              {Object.entries(types).map(([k, n]) => (
                <option value={k} key={k}>
                  {n}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() =>
                setRows([
                  ...rows,
                  {
                    name: types[kind],
                    provider_type: kind,
                    model: providerDefaults[kind]?.model ?? "",
                    base_url: providerDefaults[kind]?.base_url ?? "",
                    api_key: "",
                    priority: rows.length + 1,
                    enabled: true,
                    timeout_seconds: 30,
                    max_tokens: 2048,
                  },
                ])
              }
            >
              <Plus size={16} />
              Добавить
            </button>
          </div>
        </div>
        {rows.map((p, i) => {
          const saved = savedRows.find((row) => row.id === p.id);
          const canLoad = saved && p.base_url === saved.base_url && p.api_key === saved.api_key;
          const catalog = canLoad && p.id !== undefined ? models[p.id] : undefined;
          const modelList = catalog?.list;
          const options = modelList && p.model && !modelList.includes(p.model)
            ? [p.model, ...modelList]
            : modelList;
          return (
          <section className="panel provider" key={p.id ?? "new" + i}>
            <div className="panel-head">
              <div>
                <small>Приоритет {i + 1}</small>
                <h2>{p.name || types[p.provider_type]}</h2>
              </div>
              <Toggle
                label="Включена"
                on={p.enabled}
                set={(v) => change(i, { enabled: v })}
              />
            </div>
            <div className="form-grid">
              {(
                [
                  ["name", "Название", "text"],
                  ["base_url", "Базовый адрес", "url"],
                  ["api_key", "Ключ доступа", "password"],
                ] as const
              ).map(([k, label, type]) => (
                <label key={k}>
                  {label}
                  <input
                    required={k !== "api_key"}
                    type={type}
                    value={p[k]}
                    onChange={(e) => change(i, { [k]: e.target.value })}
                  />
                </label>
              ))}
              <div className="model-field">
                <label>
                  Модель
                  {options && !catalog?.manual ? (
                    <select
                      required
                      value={p.model ? `model:${p.model}` : ""}
                      onChange={(e) => {
                        const value = e.target.value;
                        if (value === "manual") {
                          setModels((previous) => ({
                            ...previous,
                            [p.id!]: { list: modelList!, manual: true },
                          }));
                        } else {
                          change(i, { model: value.slice("model:".length) });
                        }
                      }}
                    >
                      {!p.model && <option value="" disabled>Выберите модель</option>}
                      {options.map((id) => (
                        <option key={id} value={`model:${id}`}>{id}</option>
                      ))}
                      <option value="manual">Ввести модель вручную...</option>
                    </select>
                  ) : (
                    <input
                      type="text"
                      required
                      autoFocus={catalog?.manual}
                      placeholder="Идентификатор модели"
                      value={p.model}
                      onChange={(e) => change(i, { model: e.target.value })}
                    />
                  )}
                </label>
                <button
                  type="button"
                  disabled={!canLoad}
                  title={!canLoad ? "Сначала сохраните адрес и ключ провайдера" : undefined}
                  onClick={() => action.run(async () => {
                    const list = await api<string[]>("/providers/" + p.id + "/models");
                    setModels((previous) => ({ ...previous, [p.id!]: { list } }));
                  })}
                >
                  Загрузить модели
                </button>
                {modelList && (
                  <p className="model-status muted" role="status">
                    Загружено моделей — {modelList.length}
                  </p>
                )}
              </div>
            </div>
            <div className="toolbar">
              <button type="button" disabled={!i} onClick={() => move(i, -1)}>
                <ArrowUp size={15} />
                Выше
              </button>
              <button
                type="button"
                disabled={i === rows.length - 1}
                onClick={() => move(i, 1)}
              >
                <ArrowDown size={15} />
                Ниже
              </button>
              <button
                type="button"
                onClick={() =>
                  action.run(async () => {
                    const saved = await save();
                    const start = performance.now();
                    const r = await api<{ ok: boolean }>(
                      "/providers/" + saved[i].id + "/test",
                      "POST",
                    );
                    setHealth((h) => ({
                      ...h,
                      [saved[i].id!]: r.ok
                        ? "На связи · " +
                          Math.round(performance.now() - start) +
                          " мс"
                        : "Модель недоступна",
                    }));
                    return "Проверена сохранённая конфигурация.";
                  })
                }
              >
                <Radio size={15} />
                Проверить модель
              </button>
              <button
                type="button"
                aria-label={"Удалить " + p.name}
                onClick={() => setRows(rows.filter((_, j) => j !== i))}
              >
                <Trash2 size={15} />
              </button>
            </div>
            {p.id && health[p.id] && <p role="status">{health[p.id]}</p>}
          </section>
          );
        })}
        <button className="primary">
          <Save size={16} />
          Сохранить очередь
        </button>
      </fieldset>
      <Note text={action.notice} />
    </form>
  );
}
function Prompt({ initial }: { initial: Settings }) {
  const [prompt, set] = useState(initial.system_prompt),
    [knowledgeBase, setKnowledgeBase] = useState(initial.knowledge_base),
    [ignoredPatterns, setIgnoredPatterns] = useState(initial.ignored_message_patterns.join("\n")),
    [replyLimit, setReplyLimit] = useState(String(initial.max_bot_replies_per_session)),
    [temp, setTemp] = useState(initial.temperature),
    [limit, setLimit] = useState(initial.history_limit),
    a = useAction();
  return (
    <form
      className="panel prompt"
      onSubmit={(e) => {
        e.preventDefault();
        void a.run(async () => {
          const saved = await api<Settings>("/settings", "PUT", {
            system_prompt: prompt,
            knowledge_base: knowledgeBase,
            ignored_message_patterns: ignoredPatterns.split(/\r?\n/).filter((line) => line.trim() !== ""),
            max_bot_replies_per_session: Number(replyLimit),
            temperature: temp,
            history_limit: limit,
          });
          set(saved.system_prompt);
          setKnowledgeBase(saved.knowledge_base);
          setIgnoredPatterns(saved.ignored_message_patterns.join("\n"));
          setReplyLimit(String(saved.max_bot_replies_per_session));
          setTemp(saved.temperature);
          setLimit(saved.history_limit);
          return "Правила ассистента сохранены.";
        });
      }}
    >
      <fieldset disabled={a.busy}>
        <div className="panel-head">
          <h2>Правила ассистента</h2>
        </div>
        <label>
          Системный промпт
          <textarea
            required
            maxLength={32000}
            rows={7}
            value={prompt}
            onChange={(e) => set(e.target.value)}
          />
        </label>
        <label>
          База знаний магазина (FAQ, доставка, самовывоз)
          <span className="muted">
            Укажите подтверждённые условия доставки и самовывоза, график работы,
            сведения об оригинальности и ответы на частые вопросы.
          </span>
          <textarea
            maxLength={32000}
            rows={7}
            value={knowledgeBase}
            onChange={(e) => setKnowledgeBase(e.target.value)}
          />
        </label>
        <button
          type="button"
          onClick={() =>
            a.run(async () => {
              set(
                (await api<{ text: string }>("/settings/default-prompt")).text,
              );
              return "Базовый промпт восстановлен в редакторе.";
            })
          }
        >
          Сбросить на базовый промпт
        </button>
        <div className="form-grid">
          <label>
            Температура
            <input
              type="number"
              min="0"
              max="1"
              step=".01"
              required
              value={temp}
              onChange={(e) => setTemp(+e.target.value)}
            />
          </label>
          <label>
            Память диалога, сообщений
            <input
              type="number"
              min="1"
              max="200"
              required
              value={limit}
              onChange={(e) => setLimit(+e.target.value)}
            />
          </label>
        </div>
        <label>
          Лимит ответов бота за диалог
          <span className="muted">
            По достижении лимита бот переведёт диалог на оператора, если перевод включён. 0 — без ограничения.
          </span>
          <input
            type="number"
            min="0"
            max="50"
            step="1"
            required
            value={replyLimit}
            onChange={(e) => setReplyLimit(e.target.value)}
          />
        </label>
        <label>
          Игнорировать автоматические сообщения (шаблоны)
          <span className="muted">
            Укажите по одному шаблону на строку. Например, автоматическая отбивка при подписке
            через MAX — бот не будет на неё отвечать и звать оператора.
          </span>
          <textarea
            rows={4}
            value={ignoredPatterns}
            onChange={(e) => setIgnoredPatterns(e.target.value)}
          />
        </label>
        <button className="primary">
          <Check size={16} />
          Сохранить правила
        </button>
        <Note text={a.notice} />
      </fieldset>
    </form>
  );
}
