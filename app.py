from flask import Flask, request, jsonify, send_from_directory
import requests
import os
import threading
import logging
from datetime import datetime

app = Flask(__name__, static_folder='static')
logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

# ── Trạng thái ──────────────────────────────────────────────
state = {
    "cookies": {},
    "username": "",
    "password": "",
    "auto": False,
    "interval": 60,
    "last_refill": None,
    "last_check": None,
    "status": "Chưa đăng nhập",
    "data_mb": None,
    "logs": [],
}
auto_stop = threading.Event()
auto_thread = None

BASE_LOGIN = "https://login.alditalk-kundenbetreuung.de"
BASE_PORTAL = "https://www.alditalk-kundenportal.de"
OFFER_URL = f"{BASE_PORTAL}/scs/bff/scs-209-selfcare-dashboard-bff/selfcare-dashboard/v1/offer/updateUnlimited"
OVERVIEW_URL = f"{BASE_PORTAL}/scs/bff/scs-209-selfcare-dashboard-bff/selfcare-dashboard/v1/overview"

PAYLOAD = {
    "amount": "1048576",
    "offerId": "ac590afd-3624-41cf-8f65-fcd8a8ec1ee0",
    "refillThresholdValue": "1048576",
    "subscriptionId": "24319183",
    "updateOfferResourceID": "48"
}

def add_log(msg, tag="info"):
    ts = datetime.now().strftime("%H:%M:%S")
    state["logs"].insert(0, {"time": ts, "msg": msg, "tag": tag})
    state["logs"] = state["logs"][:50]
    log.info(msg)

def get_session():
    s = requests.Session()
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "de-DE,de;q=0.9",
    })
    return s

def login(username, password):
    """Đăng nhập ForgeRock và lấy cookies."""
    try:
        s = get_session()

        # Bước 1: Lấy authId
        auth_url = (
            f"{BASE_LOGIN}/signin/json/realms/root/realms/alditalk/authenticate"
            f"?service=Login&locale=de&authIndexType=service&authIndexValue=Login"
        )
        r1 = s.post(auth_url, json={}, headers={
            "Content-Type": "application/json",
            "X-Password": "anonymous",
            "X-Username": "anonymous",
            "X-NoSession": "true",
        })
        if not r1.ok:
            add_log(f"Lỗi bước 1: {r1.status_code}", "err")
            return False

        data1 = r1.json()
        auth_id = data1.get("authId", "")
        callbacks = data1.get("callbacks", [])

        # Bước 2: Điền username/password vào callbacks
        for cb in callbacks:
            cb_type = cb.get("type", "")
            for inp in cb.get("input", []):
                name = inp.get("name", "")
                if "IDToken1" in name or "username" in name.lower():
                    inp["value"] = username
                elif "IDToken2" in name or "password" in name.lower():
                    inp["value"] = password

        r2 = s.post(auth_url, json={
            "authId": auth_id,
            "callbacks": callbacks,
            "header": "custom.alditalk.pageTitle.remainingALL",
            "stage": "stage-loginPage"
        }, headers={"Content-Type": "application/json"})

        if not r2.ok:
            add_log(f"Lỗi bước 2: {r2.status_code}", "err")
            return False

        data2 = r2.json()

        # Kiểm tra có token không
        token_id = data2.get("tokenId", "")
        if not token_id:
            add_log("Đăng nhập thất bại — sai mật khẩu?", "err")
            return False

        # Bước 3: Lấy cookie từ portal
        r3 = s.get(f"{BASE_PORTAL}/portal/auth/uebersicht/",
                   allow_redirects=True, timeout=15)

        # Lưu cookies từ session
        state["cookies"] = dict(s.cookies)
        state["username"] = username
        state["password"] = password
        state["status"] = "Đã đăng nhập"
        add_log("Đăng nhập thành công!", "ok")
        return True

    except Exception as e:
        add_log(f"Lỗi đăng nhập: {e}", "err")
        return False

def make_headers():
    cookie_str = "; ".join([f"{k}={v}" for k, v in state["cookies"].items()])
    return {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "Cookie": cookie_str,
        "Origin": BASE_PORTAL,
        "Referer": f"{BASE_PORTAL}/portal/auth/uebersicht/",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
    }

def check_data():
    """Kiểm tra dung lượng còn lại."""
    try:
        resp = requests.get(OVERVIEW_URL, headers=make_headers(), timeout=15)
        if resp.ok:
            data = resp.json()
            # Tìm trong usageItems
            for item in data.get("usageItems", []):
                remaining = item.get("remainingVolume", 0)
                if remaining is not None:
                    mb = round(remaining / 1024 / 1024, 1)
                    state["data_mb"] = mb
                    state["last_check"] = datetime.now().strftime("%H:%M:%S")
                    return mb
        elif resp.status_code in (401, 403):
            add_log("Session hết hạn, đang đăng nhập lại...", "info")
            if login(state["username"], state["password"]):
                return check_data()
    except Exception as e:
        add_log(f"Lỗi kiểm tra dung lượng: {e}", "err")
    return None

def do_refill():
    """Thêm 1GB."""
    try:
        resp = requests.post(OFFER_URL, headers=make_headers(),
                             json=PAYLOAD, timeout=15)
        if resp.ok:
            state["last_refill"] = datetime.now().strftime("%H:%M %d/%m")
            state["status"] = "✅ Đã thêm 1 GB!"
            add_log("Đã lấy thêm 1 GB thành công", "ok")
            return True
        elif resp.status_code in (401, 403):
            add_log("Session hết hạn, đang đăng nhập lại...", "info")
            if login(state["username"], state["password"]):
                return do_refill()
            return False
        else:
            add_log(f"Lỗi {resp.status_code} — có thể chưa cần thêm", "err")
            return False
    except Exception as e:
        add_log(f"Lỗi refill: {e}", "err")
        return False

def auto_loop():
    """Vòng lặp tự động."""
    while not auto_stop.is_set():
        if state["cookies"]:
            add_log("Đang kiểm tra dung lượng...", "info")
            mb = check_data()
            if mb is not None:
                add_log(f"Dung lượng còn: {mb} MB", "info")
                if mb < 1024:
                    add_log("Dưới 1GB — đang thêm...", "info")
                    do_refill()
            else:
                do_refill()
        auto_stop.wait(state["interval"] * 60)

# ── Routes ───────────────────────────────────────────────────
@app.route('/')
def index():
    return send_from_directory('static', 'index.html')

@app.route('/login', methods=['POST'])
def do_login():
    data = request.json
    ok = login(data.get('username', ''), data.get('password', ''))
    if ok:
        return jsonify({"success": True})
    return jsonify({"success": False, "error": "Sai số điện thoại hoặc mật khẩu"}), 401

@app.route('/refill', methods=['POST'])
def refill():
    if not state["cookies"]:
        return jsonify({"success": False, "error": "Chưa đăng nhập!"}), 401
    ok = do_refill()
    return jsonify({"success": ok})

@app.route('/auto', methods=['POST'])
def set_auto():
    global auto_thread
    data = request.json
    enabled = data.get('enabled', False)
    state["interval"] = data.get('interval', 60)
    state["auto"] = enabled

    if enabled:
        auto_stop.clear()
        if auto_thread is None or not auto_thread.is_alive():
            auto_thread = threading.Thread(target=auto_loop, daemon=True)
            auto_thread.start()
        add_log(f"Tự động bật — kiểm tra mỗi {state['interval']} phút", "info")
    else:
        auto_stop.set()
        add_log("Tự động tắt", "info")

    return jsonify({"success": True})

@app.route('/status')
def get_status():
    return jsonify({
        "logged_in": bool(state["cookies"]),
        "auto": state["auto"],
        "interval": state["interval"],
        "status": state["status"],
        "last_refill": state["last_refill"],
        "last_check": state["last_check"],
        "data_mb": state["data_mb"],
        "logs": state["logs"][:20],
    })

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port)
