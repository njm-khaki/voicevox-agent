import { assign, setup, type StateValueFrom } from "xstate";

/**
 * 非同期データ取得の状態マシン (XState)。一覧取得などに使う。
 *
 *   loading --LOADED--> ready
 *   loading --LOAD_FAILED--> error
 *   任意の状態 --LOAD--> loading (再取得。前回データは previous に保持して表示を維持する)
 *
 * データ型ごとにマシンを生成するファクトリ。利用側で名前付き定数として
 * インスタンス化する (例: const devicesMachine = createLoadMachine<Device[]>("devices"))。
 */
export type LoadContext<T> = {
  data: T | null;
  previous: T | null;
  message: string | null;
};

export type LoadEvent<T> =
  | { type: "LOAD" }
  | { type: "LOADED"; data: T }
  | { type: "LOAD_FAILED"; message: string };


export function createLoadMachine<T>(id: string) {
  return setup({
    types: {
      context: {} as LoadContext<T>,
      events: {} as LoadEvent<T>,
    },
  }).createMachine({
    id,
    initial: "loading",
    context: { data: null, previous: null, message: null },
    states: {
      loading: {
        on: {
          LOAD: "loading",
          LOADED: {
            target: "ready",
            actions: assign({
              data: ({ event }) => event.data,
              previous: ({ event }) => event.data,
              message: null,
            }),
          },
          LOAD_FAILED: {
            target: "error",
            actions: assign({ message: ({ event }) => event.message }),
          },
        },
      },
      ready: {
        on: {
          LOAD: {
            target: "loading",
            actions: assign({ previous: ({ context }) => context.data }),
          },
        },
      },
      error: {
        on: {
          LOAD: "loading",
        },
      },
    },
  });
}

/** 状態名の型はマシン定義から導出する (状態名の変更が型エラーとして伝播する)。 */
export type LoadStateValue = StateValueFrom<ReturnType<typeof createLoadMachine<unknown>>>;

/** 表示に使うデータ。取得中・エラー時は前回データを返す (無ければ null)。 */
export function loadData<T>(value: LoadStateValue, context: LoadContext<T>): T | null {
  return value === "ready" ? context.data : context.previous;
}

export function isLoading(value: LoadStateValue): boolean {
  return value === "loading";
}
