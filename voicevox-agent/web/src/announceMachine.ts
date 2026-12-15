import { assign, setup, type StateValueFrom } from "xstate";

/**
 * 読み上げ画面のジョブ状態マシン (XState)。
 *
 *   idle ──SUBMIT──▶ submitting ──ACCEPTED──▶ polling ──POLL_COMPLETED──▶ completed
 *                      │                        │  ▲                          │
 *                      └─SUBMIT_FAILED─┐        │  └─POLL_UPDATE (自己遷移)    │
 *                                      ▼        ├─POLL_FAILED─┐               │
 *                               failed ◀────────┴─POLL_TIMEOUT┘ ◀─SUBMIT──────┘
 *                                 └────────────────SUBMIT (再実行)──▶ submitting
 */
export type AnnounceContext = {
  announcementId: string | null;
  serverState: string;
  text: string;
  message: string;
};

export type AnnounceEvent =
  | { type: "SUBMIT" }
  | { type: "ACCEPTED"; announcementId: string }
  | { type: "SUBMIT_FAILED"; message: string }
  | { type: "POLL_UPDATE"; serverState: string }
  | { type: "POLL_COMPLETED"; text: string }
  | { type: "POLL_FAILED"; message: string }
  | { type: "POLL_TIMEOUT" };

export const POLL_TIMEOUT_MESSAGE =
  "処理が完了しませんでした。GET /health でキューの状態を確認してください。";

export const announceMachine = setup({
  types: {
    context: {} as AnnounceContext,
    events: {} as AnnounceEvent,
  },
}).createMachine({
  // @ts-ignore-next-line: Ignoring TypeScript error for XState layout comment. Adding comments via visualization tools
  /** @xstate-layout N4IgpgJg5mDOIC5QEMB2qD2BXVBjMAdAJYQA2YAxAMoCqAQgLICSAKgNoAMAuoqAA4ZYRAC5EMqXiAAeiAKwAWAGwEA7LI4aVATkVaATBwCMAZgA0IAJ6JjHZQeOHZhlXtkAOWfoC+X82kw4+ASwWABGALYioqhQFACCAMIJAKIACizJACKcPEggAkKi4pIyCArKahoc2roGJuZWCG6GBOpVWlrybm4cbt6+IP7YeIQhEVFEMdT0zCwA+gBicUwAMlk5kgUiYhJ5pW7GbgTVzfJ6iko6em4NiIaKLeduevKG+iaKKoo+fujDQQJSKRJrFUgB5FYrOY0VKZOIZDZ5LZFXagUpnY5VLHYvS3BCGLoEQxVD7NEz6FQ-QZ-QKEQHAqbgyFzBJghipNYZbLcTaCbbFPaIPQEokqQxuL4XTq2eTyPF6F4ELRfWRqNR6HRi74DIa0gj0kEUJlQpardY8pF8lElIUi5ziyXyaUXOWWRDyDjyAgKxTuC49GwPKm6kb6jBAw3GuYsJgMZJgmjsC38K07G0IYVe+0SxRSj0uvFtUXK8W9NyKH3Bmmh3AYcJ8cjCSDTRisREpwppwVlJSqNrVHT6IxmN0Z+QqVQcByvPQqFTPa56KsBUMAM2QRHIEBbs3b+VTArRiD6siJrg0Wglxk8I8ahmJqkUz1exgrXxehh8A0wEDgkhD+C8p2h7SIgAC0p4dFB0HQdoeIQUqMFIR0xjLv8hAkOQQH8qioEIGcXoqE6UGyLIhyOHigaTg4si5ioHCql0aF6mMkTCNEUDYda3b0S0npPt0FYfC8eL3soHiOPOvS0Sor6yMxoYGjEXFdkeCAVscHhaMYrzOEYGg3KOLxaMcZEErI1ydKR84KUEtb1o2kAqSB6KOAQ17aVohgakoekqPKhL2N5Lqvl8nq2YQ66bk5lrAbhpTEq+7nyMYc6kUYXyunergEM0zzXp4uYeLOX5eEAA */
  id: "announce",
  initial: "idle",
  context: { announcementId: null, serverState: "pending", text: "", message: "" },
  states: {
    idle: {
      on: { SUBMIT: "submitting" },
    },
    submitting: {
      on: {
        ACCEPTED: {
          target: "polling",
          actions: assign({
            announcementId: ({ event }) => event.announcementId,
            serverState: "pending",
          }),
        },
        SUBMIT_FAILED: {
          target: "failed",
          actions: assign({ message: ({ event }) => event.message }),
        },
      },
    },
    polling: {
      on: {
        POLL_UPDATE: {
          actions: assign({ serverState: ({ event }) => event.serverState }),
        },
        POLL_COMPLETED: {
          target: "completed",
          actions: assign({ text: ({ event }) => event.text }),
        },
        POLL_FAILED: {
          target: "failed",
          actions: assign({ message: ({ event }) => event.message }),
        },
        POLL_TIMEOUT: {
          target: "failed",
          actions: assign({ message: POLL_TIMEOUT_MESSAGE }),
        },
      },
    },
    completed: {
      on: { SUBMIT: "submitting" },
    },
    failed: {
      on: { SUBMIT: "submitting" },
    },
  },
});

/** 状態名の型はマシン定義から導出する (状態名の変更が型エラーとして伝播する)。 */
export type AnnounceStateValue = StateValueFrom<typeof announceMachine>;

export function isAnnounceBusy(value: AnnounceStateValue): boolean {
  return value === "submitting" || value === "polling";
}

const SERVER_STATE_LABELS: Record<string, string> = {
  pending: "キュー待ちです",
  generating: "文章を生成しています",
  synthesizing: "音声を合成しています",
  playing: "再生しています",
  cleaning: "後片付けをしています",
};
// 直接読み上げモードは生成を介さないため、generating 状態の表示だけ言い換える
const DIRECT_STATE_LABELS: Record<string, string> = {
  ...SERVER_STATE_LABELS,
  generating: "読み上げを準備しています",
};

export type AnnounceStatusView = { message: string; tone: "busy" | "done" | "error" };

/** 状態から表示内容を導出する。エラー判定は文字列ではなく状態そのもので行う。 */
export function announceStatusView(
  value: AnnounceStateValue,
  context: AnnounceContext,
  mode: "generate" | "direct" = "generate",
): AnnounceStatusView | null {
  switch (value) {
    case "idle":
      return null;
    case "submitting":
      return { message: "受け付けています…", tone: "busy" };
    case "polling":
      return {
        message: `${(mode === "direct" ? DIRECT_STATE_LABELS : SERVER_STATE_LABELS)[context.serverState] ?? context.serverState}…`,
        tone: "busy",
      };
    case "completed":
      return { message: "再生が完了しました。音声ファイルは削除済みです。", tone: "done" };
    case "failed":
      return { message: context.message, tone: "error" };
    default: {
      const exhaustive: never = value;
      throw new Error(`未知の状態です: ${String(exhaustive)}`);
    }
  }
}
