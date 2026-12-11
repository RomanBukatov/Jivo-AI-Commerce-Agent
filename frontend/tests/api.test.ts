import { afterEach, expect, mock, test } from "bun:test";
import { api } from "../src/api";

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

test.each([
  [["body", "ignored_message_patterns", 1], "Проверьте шаблоны автоматических сообщений"],
  [["body", "max_bot_replies_per_session"], "Лимит ответов должен быть от 0 до 50"],
  [["body", "knowledge_base"], "База знаний превышает допустимый размер"],
  [["body", "system_prompt"], "Проверьте системный промпт"],
  [["body", "unknown"], "Проверьте заполненные поля."],
])("localizes the first FastAPI validation error at %j", async (loc, message) => {
  globalThis.fetch = mock(async () => Response.json({
    detail: [{ loc, msg: "Raw Pydantic error" }, { loc: ["body", "system_prompt"] }],
  }, { status: 422 }));

  await expect(api("/settings", "PUT", {}, "test")).rejects.toMatchObject({ status: 422, message });
});

test("uses the generic message for a 422 without validation details", async () => {
  globalThis.fetch = mock(async () => new Response("Invalid response body", { status: 422 }));

  await expect(api("/settings", "PUT", {}, "test")).rejects.toMatchObject({
    status: 422,
    message: "Проверьте заполненные поля.",
  });
});
