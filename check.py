"""
Check live/die UID Facebook và báo về Telegram — chạy bằng GitHub Actions.

Biến môi trường (đặt trong GitHub > Settings > Secrets and variables > Actions):
  BOT_TOKEN  - token bot Telegram (lấy từ @BotFather)
  CHAT_ID    - chat_id của bạn (lấy từ @userinfobot)
  UIDS       - danh sách UID, mỗi dòng 1 UID, có thể kèm ghi chú:  100012345678|Via Hà Nội
  FB_TOKEN   - (không bắt buộc) access token Facebook

Chỉ dùng thư viện có sẵn của Python, không cần pip install.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
FB_TOKEN = os.getenv("FB_TOKEN", "")
SUMMARY = os.getenv("SUMMARY", "false") == "true"   # chạy tay -> gửi báo cáo tổng
STATE_FILE = "state.json"

LIVE, DIE, UNKNOWN = "live", "die", "unknown"
VN = timezone(timedelta(hours=7))


def now() -> str:
    return datetime.now(VN).strftime("%H:%M %d/%m")


def parse_uids(raw: str) -> dict[str, str]:
    """Trả về {uid: ghi chú}."""
    out = {}
    for line in raw.splitlines():
        m = re.match(r"\s*(\d{5,20})\s*(?:[|,;\t ]\s*(.*))?$", line)
        if m:
            out[m.group(1)] = (m.group(2) or "").strip()
    return out


def http_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:      # Facebook trả lỗi kèm JSON
        return json.loads(e.read() or b"{}")


def check_once(uid: str) -> str:
    params = {"type": "normal", "redirect": "false"}
    if FB_TOKEN:
        params["access_token"] = FB_TOKEN
    try:
        js = http_json(f"https://graph.facebook.com/{uid}/picture?" + urllib.parse.urlencode(params))
    except Exception:               # không in UID ra log vì repo public ai cũng xem được log
        return UNKNOWN
    # Nick không tồn tại / bị xoá: lỗi code 100 ("does not exist").
    # Nick die (checkpoint, khoá, vô hiệu hoá): ảnh trả về là ảnh tĩnh static.xx.fbcdn.net/rsrc.php, không có height.
    # Nick live: ảnh scontent...fbcdn.net, có height.
    if "error" in js:
        err = js["error"]
        if err.get("code") == 100 or "does not exist" in str(err.get("message", "")).lower():
            return DIE
        return UNKNOWN                            # lỗi khác (giới hạn, token...) -> bỏ qua lượt này
    data = js.get("data") or {}
    url = data.get("url", "")
    if not url:
        return UNKNOWN
    if "rsrc.php" in url or "static.xx.fbcdn.net" in url or "height" not in data:
        return DIE
    return LIVE


def check_uid(uid: str) -> tuple[str, str]:
    st = check_once(uid)
    if st == DIE:                                 # check lại để tránh báo nhầm
        time.sleep(3)
        st = check_once(uid)
    return uid, st


def send(text: str) -> None:
    for i in range(0, len(text), 3800):           # Telegram giới hạn 4096 ký tự / tin
        body = urllib.parse.urlencode({
            "chat_id": CHAT_ID, "text": text[i:i + 3800], "parse_mode": "HTML",
        }).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", body, timeout=15)


def line(uid: str, note: str, icon: str) -> str:
    return f"{icon} <code>{uid}</code> {note}".rstrip()


def main() -> None:
    uids = parse_uids(os.getenv("UIDS", ""))
    if not uids:
        send("⚠️ Secret UIDS đang trống, chưa có UID nào để check.")
        return

    try:
        state = json.load(open(STATE_FILE, encoding="utf-8"))
    except Exception:
        state = {}

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = dict(pool.map(check_uid, uids))

    newly_die, revived = [], []
    for uid, st in results.items():
        old = state.get(uid, {}).get("status")
        if st == UNKNOWN:
            continue
        if st == DIE and old != DIE:
            newly_die.append(uid)
            state[uid] = {"status": DIE, "since": now()}
        elif st == LIVE and old != LIVE:
            if old == DIE:
                revived.append(uid)
            state[uid] = {"status": LIVE, "since": now()}

    state = {u: v for u, v in state.items() if u in uids}   # bỏ UID đã xoá
    json.dump(state, open(STATE_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    live = [u for u in uids if results[u] == LIVE]
    die = [u for u in uids if results[u] == DIE]
    unk = [u for u in uids if results[u] == UNKNOWN]
    print(f"live={len(live)} die={len(die)} unknown={len(unk)}")

    if newly_die:
        send(f"🚨🚨 <b>CẢNH BÁO: {len(newly_die)} UID VỪA DIE</b> ({now()})\n"
             + "\n".join(line(u, uids[u], "🔴") for u in newly_die))
    if revived:
        send(f"✅ <b>{len(revived)} UID sống lại</b> ({now()})\n"
             + "\n".join(line(u, uids[u], "🟢") for u in revived))
    if SUMMARY:
        msg = f"📋 <b>Báo cáo {now()}</b>: tổng {len(uids)} · 🟢 {len(live)} live · 🔴 {len(die)} die"
        if unk:
            msg += f" · ⚪ {len(unk)} chưa check được"
        if die:
            msg += "\n\n" + "\n".join(
                line(u, uids[u], "🔴") + f" (die từ {state.get(u, {}).get('since', '?')})" for u in die)
        send(msg)

    if len(unk) == len(uids):
        print("Không check được UID nào — có thể IP đang bị Facebook giới hạn.")
        sys.exit(0)


if __name__ == "__main__":
    main()
