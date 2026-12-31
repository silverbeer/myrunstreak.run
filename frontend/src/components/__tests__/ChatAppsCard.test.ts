import { describe, it, expect, vi, beforeEach } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import ChatAppsCard from "../ChatAppsCard.vue";
import { apiCall } from "@/config/api";

vi.mock("@/config/api", () => ({ apiCall: vi.fn() }));
const api = vi.mocked(apiCall);

const app = (channel: string, over = {}) => ({
  channel,
  available: true,
  connected: false,
  paused: false,
  reminders: false,
  ...over,
});

const mounted = async (...links: object[]) => {
  api.mockResolvedValueOnce(links);
  const w = mount(ChatAppsCard);
  await flushPromises();
  return w;
};

const press = async (w: Awaited<ReturnType<typeof mounted>>, label: string) => {
  const button = w.findAll("button").find((b) => b.text() === label);
  expect(button, label).toBeDefined();
  await button!.trigger("click");
  await flushPromises();
};

beforeEach(() => {
  api.mockReset();
});

describe("ChatAppsCard", () => {
  it("is hidden when no app is set up", async () => {
    const w = await mounted(
      app("telegram", { available: false }),
      app("slack", { available: false }),
    );
    expect(w.text()).toBe("");
  });

  it("offers only the apps that are set up", async () => {
    const w = await mounted(
      app("telegram", { available: false }),
      app("slack"),
    );
    expect(w.text()).toContain("Connect Slack");
    expect(w.text()).not.toContain("Telegram");
  });

  it("gives Telegram a link to open", async () => {
    const w = await mounted(app("telegram"));
    api.mockResolvedValueOnce({ url: "https://t.me/bot?start=abc" });
    await press(w, "Connect Telegram");
    expect(api).toHaveBeenLastCalledWith("/chat/telegram/link", {
      method: "POST",
    });
    expect(w.get("a").attributes("href")).toBe("https://t.me/bot?start=abc");
  });

  it("gives Slack a message to send", async () => {
    const w = await mounted(app("slack"));
    api.mockResolvedValueOnce({ bot: "myrunstreak", message: "connect ABC" });
    await press(w, "Connect Slack");
    expect(w.get("code").text()).toBe("connect ABC");
    expect(w.text()).toContain("myrunstreak");
    api.mockResolvedValueOnce([
      app("slack", { connected: true, reminders: true }),
    ]);
    await press(w, "I've done that");
    expect(w.text()).toContain("Reminders arrive here");
  });

  it("moves reminders to another app", async () => {
    const w = await mounted(
      app("telegram", { connected: true, reminders: true }),
      app("slack", { connected: true }),
    );
    api.mockResolvedValueOnce(null);
    api.mockResolvedValueOnce([
      app("telegram", { connected: true }),
      app("slack", { connected: true, reminders: true }),
    ]);
    await press(w, "Send reminders here");
    expect(api).toHaveBeenCalledWith("/chat/reminders", {
      method: "PUT",
      body: JSON.stringify({ channel: "slack" }),
    });
  });

  it("disconnects, and shows errors", async () => {
    const w = await mounted(app("slack", { connected: true, reminders: true }));
    api.mockResolvedValueOnce(null);
    api.mockResolvedValueOnce([app("slack")]);
    await press(w, "Disconnect");
    expect(api).toHaveBeenCalledWith("/chat/slack/link", { method: "DELETE" });
    api.mockRejectedValueOnce(new Error("slack is not responding"));
    await press(w, "Connect Slack");
    expect(w.text()).toContain("slack is not responding");
  });
});
