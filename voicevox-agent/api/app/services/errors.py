"""サービス層のドメインエラー。

サービス層は HTTP を知らない。失敗の判定（何が起きて、利用者にどう伝えるべきか）は
サービス層で完結させ、HTTPステータスへの変換は境界である routes / worker が担う。
status は「境界でそのまま使える推奨ステータス」として保持する。
"""

class AnnounceError(Exception):
    """読み上げ処理の失敗。status は境界で使う推奨HTTPステータス、detail は利用者向け文言。"""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
