"""入退室管理パッケージ。

依存方向: monitor → store / tracker / scan / mac。store・tracker・scan は
相互独立 (store は mac のみ参照)。公開APIはここから再公開し、利用側
(runtime / routes / main) はパッケージ単位で import できるようにする。
"""
from app.services.presence.mac import normalize_mac
from app.services.presence.monitor import PresenceMonitor
from app.services.presence.scan import scan_present_macs
from app.services.presence.store import DeviceRecord, OwnerStatus, PresenceStore
from app.services.presence.tracker import PresenceTracker

__all__ = ["DeviceRecord", "OwnerStatus", "PresenceMonitor", "PresenceStore", "PresenceTracker",
           "normalize_mac", "scan_present_macs"]
