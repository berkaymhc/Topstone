import os
import glob
import time
from typing import Optional, Generator, List

class LogTailer:
    """
    Hearthstone oturum log klasörünü bulur ve hedef log dosyasını (Power.log vb.)
    gerçek zamanlı olarak satır satır dinler (tail -f mantığı).
    Oturum değişimlerinde (oyun yeniden başlatıldığında) ve dosya henüz oluşmadığında
    asla çökmez, dosyanın yazılmasını bekler.
    """
    def __init__(self, logs_root: Optional[str] = None):
        from src.utils.paths import detect_hearthstone_logs_path

        self.logs_root = logs_root or detect_hearthstone_logs_path()

    def get_latest_session_dir(self) -> Optional[str]:
        """En son oluşturulan/değiştirilen Hearthstone_... klasörünü döner."""
        pattern = os.path.join(self.logs_root, "Hearthstone_*")
        dirs = [d for d in glob.glob(pattern) if os.path.isdir(d)]
        if not dirs:
            return None
        dirs.sort(key=lambda d: os.path.getmtime(d), reverse=True)
        return dirs[0]

    def find_last_create_game_offset(self, filepath: str) -> int:
        """Power.log dosyasında en son başlayan oyunun (GameState CREATE_GAME) başlangıç bayt ofsetini döner.
        Yalnızca oyun hala devam ediyorsa ofset döner; oyun bitmişse (STATE=COMPLETE) 0 döner.
        """
        if not filepath or not os.path.exists(filepath):
            return -1
        try:
            size = os.path.getsize(filepath)
            if size == 0:
                return -1
            chunk_size = 131072
            target = b"GameState.DebugPrintPower() - CREATE_GAME"
            fallback_target = b"CREATE_GAME"
            found_offset = -1
            with open(filepath, "rb") as f:
                pos = size
                remainder = b""
                while pos > 0:
                    read_size = min(pos, chunk_size)
                    pos -= read_size
                    f.seek(pos)
                    data = f.read(read_size) + remainder
                    idx = data.rfind(target)
                    if idx != -1:
                        line_start = data.rfind(b"\n", 0, idx)
                        found_offset = (pos + line_start + 1) if line_start != -1 else pos
                        break
                    if found_offset == -1:
                        f_idx = data.rfind(fallback_target)
                        if f_idx != -1:
                            l_start = data.rfind(b"\n", 0, f_idx)
                            found_offset = (pos + l_start + 1) if l_start != -1 else pos
                    remainder = data[:len(target)]

                # KRİTİK DENETİM: Bu maç hala devam ediyor mu yoksa bitti mi?
                if found_offset >= 0:
                    f.seek(found_offset)
                    markers = (b"tag=STATE value=COMPLETE", b"value=FINAL_GAMEOVER")
                    tail = b""
                    while True:
                        block = f.read(1024 * 1024)
                        if not block:
                            break
                        window = tail + block
                        if any(mk in window for mk in markers):
                            # Oyun zaten bitmiş; geçmiş oyunu yeniden oynatma, -1 dönerek dosya sonunu bekle
                            return -1
                        tail = window[-64:]
                    return found_offset
        except Exception:
            pass
        return -1

    def tail(self, log_name: str, poll_interval: float = 0.05, from_end: bool = True) -> Generator[str, None, None]:
        """Belirtilen log dosyasını satır satır dinler."""
        for batch in self.tail_batches(log_name, poll_interval=poll_interval, from_end=from_end):
            for line in batch:
                yield line

    def tail_batches(
        self,
        log_name: str,
        poll_interval: float = 0.05,
        from_end: bool = True,
        max_batch: int = 50000,
    ) -> Generator[List[str], None, None]:
        """
        Belirtilen log dosyasını dinler ve hazır bekleyen tüm yeni satırları
        tek bir liste (batch) halinde üretir; böylece mid-game catch-up sırasında
        binlerce satır anlık olarak tek seferde işlenebilir.
        """
        current_session = None
        file_obj = None
        target_file = None
        pending_partial = ""  # text of a line Hearthstone has not finished writing yet
        last_dir_scan = 0.0
        latest_dir = None

        while True:
            try:
                # Re-scanning the Logs folder on every 30 ms poll is wasteful; new sessions only
                # appear when Hearthstone restarts, so check every 2 s.
                now = time.monotonic()
                if now - last_dir_scan >= 2.0 or latest_dir is None:
                    latest_dir = self.get_latest_session_dir()
                    last_dir_scan = now

                # Yeni oturum klasörü açılmış mı kontrol et
                if latest_dir and latest_dir != current_session:
                    current_session = latest_dir
                    target_file = os.path.join(current_session, log_name)
                    if file_obj:
                        try:
                            file_obj.close()
                        except Exception:
                            pass
                        file_obj = None
                    pending_partial = ""
                    print(f"[LogTailer] Aktif oturum dizini: {current_session}")

                # Hedef dosya henüz açılmadıysa ve diskte mevcutsa aç
                if not file_obj and target_file and os.path.exists(target_file):
                    try:
                        file_obj = open(target_file, "r", encoding="utf-8", errors="ignore")
                        if from_end and current_session == self.get_latest_session_dir():
                            if "Power.log" in target_file:
                                game_offset = self.find_last_create_game_offset(target_file)
                                if game_offset >= 0:
                                    file_obj.seek(game_offset, os.SEEK_SET)
                                    print(f"[LogTailer] Aktif/son oyun başlangıcına sarıldı (Mid-game recovery): ofset={game_offset}")
                                else:
                                    file_obj.seek(0, os.SEEK_END)
                            else:
                                file_obj.seek(0, os.SEEK_END)
                        from_end = False
                        print(f"[LogTailer] Dosya dinleniyor: {target_file}")
                    except Exception:
                        file_obj = None

                if file_obj:
                    try:
                        curr_pos = file_obj.tell()
                        if os.path.exists(target_file) and os.path.getsize(target_file) < curr_pos:
                            file_obj.seek(0, os.SEEK_SET)
                            pending_partial = ""

                        batch: List[str] = []
                        while len(batch) < max_batch:
                            line = file_obj.readline()
                            if not line:
                                break
                            if not line.endswith("\n"):
                                # Hearthstone is mid-write: keep the fragment and finish it on the next poll
                                # instead of parsing half a line (and the rest as a bogus second line).
                                pending_partial += line
                                break
                            if pending_partial:
                                line = pending_partial + line
                                pending_partial = ""
                            batch.append(line.rstrip("\r\n"))

                        if batch:
                            yield batch
                            continue
                    except Exception:
                        pass

                time.sleep(poll_interval)
            except Exception:
                time.sleep(poll_interval)
