/**
 * Web側の状態管理基盤 (XState)。
 *
 * XState はデフォルトでは、現在の状態で受け付けないイベントを黙って無視する。
 * 本システムでは API側・従来の自前マシンと同じく「不正な遷移は即座に失敗させる」
 * 方針を維持するため、sendChecked で遷移可否を確認してから送信する。
 */

export class InvalidTransitionError extends Error {
  constructor(stateValue: string, eventType: string) {
    super(`状態 ${stateValue} に対するイベント ${eventType} は許可されていません`);
    this.name = "InvalidTransitionError";
  }
}

/** sendChecked が必要とする actor の最小インターフェース (XState の Actor が満たす)。 */
type CheckableActor<TEvent> = {
  getSnapshot(): { can(event: TEvent): boolean; value: unknown };
  send(event: TEvent): void;
};

/**
 * 遷移できないイベントは InvalidTransitionError で即座に失敗させる send。
 * 停止済み actor (画面破棄後など) への送信は XState 側で無視され、例外にはならない。
 */
export function sendChecked<TEvent extends { type: string }>(
  actor: CheckableActor<TEvent>,
  event: TEvent,
): void {
  const snapshot = actor.getSnapshot();
  if (!snapshot.can(event)) {
    throw new InvalidTransitionError(String(snapshot.value), event.type);
  }
  actor.send(event);
}
