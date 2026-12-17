"""在席状態トラッカー (純粋ロジック)。スキャン結果の列から入退室イベントを抽出する。"""
from typing import TypedDict

class _TrackerState(TypedDict):
    present: bool
    left_at: float | None
    first_missed_at: float | None
    hits: int

class PresenceTracker:
    """スキャン結果の列から入退室イベントを抽出する。

    observe() の戻り値: None / ("left", left_at) / ("returned", left_at)
    left_at は退出イベントでは「退出時刻」、復帰イベントでは「外出開始時刻」。

    判定ポリシー:
    - 退出: 不在が leave_aging_sec 秒継続したら確定する (回数ではなく時間で数える
      ため、スキャン間隔を変えても誤判定の起きやすさは変わらない)。
      退出時刻は「最初に不在を観測した時刻」とする
    - 復帰: return_confirm_scans 回の連続検出で確定する (1回だけの瞬間的な
      検出では復帰とせず、玄関付近の電波の揺らぎによるフラッピングを防ぐ)
    - 初回観測はベースラインとして無言で状態を確定する (起動時の誤アナウンス防止)
    """

    def __init__(self, leave_aging_sec: float = 180.0, return_confirm_scans: int = 2) -> None:
        self.leave_aging_sec = leave_aging_sec
        self.return_confirm_scans = max(1, return_confirm_scans)
        self._state: dict[str, _TrackerState] = {}

    def seed(self, mac: str, present: bool, left_at: float | None) -> None:
        """永続化された状態で初期化する (再起動後も退出時刻を引き継ぐ)。"""
        self._state[mac] = {"present": present, "left_at": left_at,
                            "first_missed_at": None, "hits": 0}

    def is_known(self, mac: str) -> bool:
        return mac in self._state

    def forget(self, mac: str) -> None:
        """デバイス削除時に呼ぶ。残っていると再登録時に古い退出時刻で誤計算する。"""
        self._state.pop(mac, None)

    def current(self, mac: str) -> tuple[bool, float | None] | None:
        """現在の (present, left_at) を返す。未観測は None。"""
        st = self._state.get(mac)
        if st is None:
            return None
        return st["present"], st["left_at"]

    def observe(self, mac: str, seen: bool, now: float) -> tuple[str, float | None] | None:
        st = self._state.get(mac)
        if st is None:
            self._state[mac] = {"present": seen, "left_at": None if seen else now,
                                "first_missed_at": None, "hits": 0}
            return None
        if seen:
            st["first_missed_at"] = None  # 見えたらエージングはリセット
            if st["present"]:
                st["hits"] = 0
                return None
            st["hits"] += 1
            if st["hits"] >= self.return_confirm_scans:
                st["present"] = True
                st["hits"] = 0
                left_at, st["left_at"] = st["left_at"], None
                return ("returned", left_at)
            return None
        st["hits"] = 0
        if not st["present"]:
            return None
        first_missed = st["first_missed_at"]
        if first_missed is None:
            first_missed = now
            st["first_missed_at"] = now
        if now - first_missed >= self.leave_aging_sec:
            st["present"] = False
            st["first_missed_at"] = None
            st["left_at"] = first_missed
            return ("left", first_missed)
        return None
