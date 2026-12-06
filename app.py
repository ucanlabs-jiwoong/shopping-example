"""쌀담 온라인 쇼핑몰 (교육용 가상 사례) - 상품 화면, 상품 관리, 회원 기능."""
import base64
import csv
import hmac
import json
import os
import re
import secrets
import sqlite3
from datetime import datetime
from functools import wraps
from pathlib import Path

import click
import requests

from flask import (
    Flask,
    abort,
    jsonify,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
PRODUCTS_CSV = BASE_DIR / "products.csv"  # 원본. 읽기만 한다.
IMAGES_DIR = BASE_DIR / "images"  # 원본 사진. 읽기만 한다.
UPLOADS_DIR = BASE_DIR / "uploads"  # 관리 화면에서 올린 사진
DB_PATH = Path(os.environ.get("SHOP_DB", BASE_DIR / "shop.sqlite3"))
ENV_FILE = BASE_DIR / ".env"

STATUS_PREORDER = "사전 예약"
STATUS_ON_SALE = "판매 중"
STATUS_UPCOMING = "출시 예정"
STATUS_STOPPED = "판매 중지"
STATUSES = [STATUS_PREORDER, STATUS_ON_SALE, STATUS_UPCOMING, STATUS_STOPPED]

CODE_PATTERN = re.compile(r"[A-Z0-9-]{1,40}")
MAX_IMAGE_BYTES = 3 * 1024 * 1024
# 확장자 -> 파일 앞부분으로 판별한 형식
IMAGE_EXTENSIONS = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "webp": "webp"}
SAVE_EXTENSION = {"jpeg": "jpg", "png": "png", "webp": "webp"}

TEXT_FIELDS = ["brand", "name", "status", "launch_plan", "ingredients", "test_status", "usage"]
NUMBER_FIELDS = {"volume_ml": "용량", "price": "판매가", "stock": "재고"}

EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
PASSWORD_MIN, PASSWORD_MAX = 8, 128
LOGIN_FAILED = "이메일 또는 비밀번호가 맞지 않습니다"

# 주문 상태. 13강에서 결제를 붙이면 '결제 완료' 주문이 생긴다.
ORDER_PENDING = "결제 대기"
ORDER_PAID = "결제 완료"
ORDER_PREPARING = "배송 준비"
ORDER_DELIVERED = "배송 완료"
PAID_STATUSES = (ORDER_PAID, ORDER_PREPARING, ORDER_DELIVERED)  # 결제가 끝난 주문
SHIPPING_STATUSES = (ORDER_PREPARING, ORDER_DELIVERED)  # 관리자가 바꿀 수 있는 상태
LOW_STOCK = 5

MAX_PER_ORDER = 5  # 상품별 한 주문 최대 수량
SHIPPING_FEE = 3000
FREE_SHIPPING_FROM = 40000  # 상품 합계가 이 금액 이상이면 배송비 무료
PACK_LABELS = {"basic": "기본 포장", "gift": "선물 포장"}
PHONE_PATTERN = re.compile(r"[0-9]{2,4}-?[0-9]{3,4}-?[0-9]{4}")

TOSS_CONFIRM_URL = "https://api.tosspayments.com/v1/payments/confirm"
TOSS_KEY_MISSING = "테스트 결제 키를 .env에 넣은 뒤 서버를 다시 시작하세요"
PENDING_NOTE = "주문은 결제 대기로 남습니다"


def load_env():
    """.env 파일의 '이름=값' 줄을 환경 변수로 읽는다. 이미 있는 환경 변수는 바꾸지 않는다."""
    if not ENV_FILE.is_file():
        return
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


load_env()
if not os.environ.get("SECRET_KEY"):
    raise SystemExit(
        "SECRET_KEY가 없습니다. .env.example을 .env로 복사하고 SECRET_KEY= 뒤에 값을 넣어 주세요.\n"
        "값 만들기: python -c \"import secrets; print(secrets.token_hex(32))\""
    )

# 토스페이먼츠 키. 테스트 키(test_ck_, test_sk_)만 받는다. 값은 로그나 화면에 내보내지 않는다.
TOSS_CLIENT_KEY = os.environ.get("TOSS_CLIENT_KEY", "").strip()
TOSS_SECRET_KEY = os.environ.get("TOSS_SECRET_KEY", "").strip()


def toss_ready():
    return TOSS_CLIENT_KEY.startswith("test_ck_") and TOSS_SECRET_KEY.startswith("test_sk_")


app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ["SECRET_KEY"],
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # HTTPS로 배포한 서버에서는 .env에 COOKIE_SECURE=1을 넣어 쿠키를 HTTPS로만 보내게 한다.
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "") == "1",
    # 사진 한 장은 3MB까지 받는다. 요청 전체는 여유를 두고 8MB에서 끊는다.
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,
)


# nginx 뒤에서 돌 때(.env에 BEHIND_PROXY=1) nginx가 넘겨준 접속 주소와 프로토콜을 믿고 쓴다.
if os.environ.get("BEHIND_PROXY", "") == "1":
    from werkzeug.middleware.proxy_fix import ProxyFix

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


# ---------- 데이터베이스 ----------

def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    """표를 만들고, 처음 한 번만 products.csv의 상품을 옮겨 넣는다."""
    conn = connect()
    with conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS products (
                code        TEXT PRIMARY KEY,
                brand       TEXT NOT NULL,
                name        TEXT NOT NULL,
                volume_ml   INTEGER NOT NULL,
                price       INTEGER NOT NULL,
                stock       INTEGER NOT NULL,
                status      TEXT NOT NULL,
                launch_plan TEXT NOT NULL DEFAULT '',
                ingredients TEXT NOT NULL DEFAULT '',
                test_status TEXT NOT NULL DEFAULT '',
                usage       TEXT NOT NULL DEFAULT '',
                image       TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS users (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                email         TEXT NOT NULL UNIQUE,
                name          TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                is_admin      INTEGER NOT NULL DEFAULT 0,
                created_at    TEXT NOT NULL
            );
            -- items: [{"code": 상품코드, "name": 상품명, "price": 단가, "qty": 수량}, ...] 형식의 JSON
            -- amount: 배송비를 더해 실제로 결제한 금액
            CREATE TABLE IF NOT EXISTS orders (
                order_no     TEXT PRIMARY KEY,
                user_id      INTEGER NOT NULL REFERENCES users(id),
                items        TEXT NOT NULL,
                amount       INTEGER NOT NULL,
                shipping_fee INTEGER NOT NULL,
                recipient    TEXT NOT NULL,
                phone        TEXT NOT NULL,
                address      TEXT NOT NULL,
                status       TEXT NOT NULL,
                created_at   TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """
        )
        seeded = conn.execute("SELECT 1 FROM meta WHERE key = 'csv_seeded'").fetchone()
        empty = conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0
        if not seeded and empty:
            with open(PRODUCTS_CSV, encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    code = row["제품코드"].strip()
                    image = f"images/{code}.jpg"
                    conn.execute(
                        "INSERT INTO products VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            code,
                            row["브랜드"].strip(),
                            row["제품명"].strip(),
                            int(row["용량_ml"]),
                            int(row["판매가_원"]),
                            int(row["재고"]),
                            row["판매상태"].strip(),
                            row["출시계획"].strip(),
                            row["공개성분"].strip(),
                            row["시험상태"].strip(),
                            row["사용방법"].strip(),
                            image if (BASE_DIR / image).is_file() else "",
                        ),
                    )
        # 13강: 결제 승인 기록을 남길 칸을 더한다.
        order_columns = {r["name"] for r in conn.execute("PRAGMA table_info(orders)")}
        for column in ("payment_key", "paid_at"):
            if column not in order_columns:
                conn.execute(f"ALTER TABLE orders ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        conn.execute("INSERT OR IGNORE INTO meta VALUES ('csv_seeded', '1')")
    conn.close()


def to_product(row):
    p = dict(row)
    p["upcoming"] = p["status"] == STATUS_UPCOMING
    p["orderable"] = p["status"] not in (STATUS_UPCOMING, STATUS_STOPPED)
    p["sold_out"] = p["orderable"] and p["stock"] <= 0
    p["can_buy"] = p["orderable"] and p["stock"] > 0
    p["buy_limit"] = min(MAX_PER_ORDER, p["stock"]) if p["can_buy"] else 0
    image = p["image"]
    if image.startswith("uploads/") and (BASE_DIR / image).is_file():
        p["image_url"] = url_for("uploaded_image", filename=image.split("/", 1)[1])
        p["has_photo"] = True
    elif image.startswith("images/") and (BASE_DIR / image).is_file():
        p["image_url"] = url_for("product_image", filename=image.split("/", 1)[1])
        p["has_photo"] = True
    else:
        p["image_url"] = url_for("static", filename="default-product.svg")
        p["has_photo"] = False
    return p


def all_products():
    rows = get_db().execute("SELECT * FROM products ORDER BY rowid").fetchall()
    return [to_product(r) for r in rows]


def visible_products():
    """판매 중지 상품은 손님이 보는 목록에서 숨긴다."""
    return [p for p in all_products() if p["status"] != STATUS_STOPPED]


def find_product(code):
    row = get_db().execute("SELECT * FROM products WHERE code = ?", (code,)).fetchone()
    return to_product(row) if row else None


# ---------- 위조 방지값(CSRF 토큰) ----------

def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_urlsafe(32)
    return session["csrf_token"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def check_csrf():
    if request.method == "POST":
        expected = session.get("csrf_token", "")
        # 폼은 숨은 칸으로, 스크립트가 보내는 JSON 요청은 X-CSRF-Token 헤더로 토큰을 보낸다.
        sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        if not expected or not hmac.compare_digest(expected, sent):
            abort(400)


# ---------- 회원 ----------

@app.before_request
def load_user():
    """세션에 든 회원 번호로 회원을 찾아 g.user에 둔다. 없으면 None이다."""
    g.user = None
    user_id = session.get("user_id")
    if user_id is not None:
        g.user = get_db().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if g.user is None:
            session.pop("user_id", None)


@app.context_processor
def inject_user():
    return {"current_user": g.get("user")}


def safe_next(target):
    """로그인 뒤 돌아갈 주소. 이 사이트 안의 경로만 받는다."""
    if target and target.startswith("/") and not target.startswith(("//", "/\\")):
        return target
    return None


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)

    return wrapped


@app.before_request
def guard_admin():
    """/admin으로 시작하는 모든 주소는 관리자만 연다. 경로가 새로 생겨도 여기서 한 번에 막는다."""
    if request.path == "/admin" or request.path.startswith("/admin/"):
        if g.user is None:
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        if not g.user["is_admin"]:
            abort(403)


def admin_required(view):
    """로그인하지 않았으면 로그인 화면으로 보내고, 관리자가 아니면 403으로 거부한다."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        if not g.user["is_admin"]:
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def start_session(user_id):
    """로그인 전 세션을 버리고 새로 시작한다."""
    session.clear()
    session["user_id"] = user_id
    csrf_token()


@app.template_filter("won")
def won(value):
    return f"{value:,}원"


# ---------- 손님이 보는 화면 ----------

@app.route("/")
def index():
    return render_template("index.html", products=visible_products())


@app.route("/products")
def product_list():
    return render_template("products.html", products=visible_products())


@app.route("/products/<code>")
def product_detail(code):
    p = find_product(code)
    if p is None:
        abort(404)
    return render_template("product_detail.html", p=p)


@app.route("/cart")
def cart():
    return render_template("cart.html")


@app.route("/api/cart-products")
def cart_products():
    """장바구니가 쓰는 현재 상품 정보. 지금 살 수 있는 상품만 돌려준다."""
    return jsonify(
        {
            p["code"]: {
                "name": p["name"],
                "volume_ml": p["volume_ml"],
                "price": p["price"],
                "limit": p["buy_limit"],
                "image_url": p["image_url"],
                "url": url_for("product_detail", code=p["code"]),
            }
            for p in all_products()
            if p["can_buy"]
        }
    )


# ---------- 주문서 · 결제 ----------

def api_error(message, status=400, **extra):
    return jsonify({"ok": False, "message": message, **extra}), status


@app.route("/checkout")
@login_required
def checkout():
    return render_template(
        "checkout.html",
        toss_ready=toss_ready(),
        toss_client_key=TOSS_CLIENT_KEY if toss_ready() else "",
        key_missing=TOSS_KEY_MISSING,
        pending_note=PENDING_NOTE,
    )


def price_cart(raw_items):
    """장바구니의 상품코드·포장·수량만 받아 상품표 가격으로 다시 계산한다.

    브라우저가 보낸 가격이나 합계는 읽지 않는다. 문제가 있으면 (None, 안내 문구)를 돌려준다.
    """
    if not isinstance(raw_items, list) or not raw_items:
        return None, "장바구니에 담은 상품이 없습니다."
    if len(raw_items) > 40:
        return None, "한 번에 주문할 수 있는 상품 종류를 넘었습니다."

    lines, per_code = [], {}
    for item in raw_items:
        if not isinstance(item, dict):
            return None, "장바구니 내용을 읽을 수 없습니다."
        code, pack, qty = item.get("code"), item.get("pack"), item.get("qty")
        if not isinstance(code, str) or pack not in PACK_LABELS:
            return None, "장바구니 내용을 읽을 수 없습니다."
        if isinstance(qty, bool) or not isinstance(qty, int) or qty < 1:
            return None, "수량은 1 이상의 숫자여야 합니다."
        per_code[code] = per_code.get(code, 0) + qty
        lines.append((code, pack, qty))

    products = {}
    for code, total_qty in per_code.items():
        p = find_product(code)
        if p is None:
            return None, "삭제된 상품이 있습니다. 장바구니를 다시 확인해 주세요."
        if not p["can_buy"]:
            return None, f"‘{p['name']}’ 상품은 지금 주문할 수 없습니다."
        if total_qty > MAX_PER_ORDER:
            return None, f"‘{p['name']}’ 상품은 한 주문에 {MAX_PER_ORDER}개까지 살 수 있습니다."
        if total_qty > p["stock"]:
            return None, f"‘{p['name']}’ 상품은 {p['stock']}개까지 살 수 있습니다."
        products[code] = p

    items = [
        {"code": code, "name": products[code]["name"], "pack": pack, "price": products[code]["price"], "qty": qty}
        for code, pack, qty in lines
    ]
    subtotal = sum(i["price"] * i["qty"] for i in items)
    shipping = 0 if subtotal >= FREE_SHIPPING_FROM else SHIPPING_FEE
    return {"items": items, "subtotal": subtotal, "shipping": shipping, "amount": subtotal + shipping}, None


@app.route("/api/orders", methods=["POST"])
def api_orders():
    if g.user is None:
        return api_error("로그인한 뒤 주문해 주세요.", 401)
    if not toss_ready():
        return api_error(TOSS_KEY_MISSING, 503)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return api_error("주문 내용을 읽을 수 없습니다.")

    priced, problem = price_cart(body.get("items"))
    if problem:
        return api_error(problem)

    fields = {k: str(body.get(k) or "").strip() for k in ("recipient", "phone", "address")}
    errors = {}
    if not fields["recipient"]:
        errors["recipient"] = "받는 사람을 입력해 주세요."
    elif len(fields["recipient"]) > 50:
        errors["recipient"] = "받는 사람은 50자 이하로 입력해 주세요."
    if not fields["phone"]:
        errors["phone"] = "연락처를 입력해 주세요."
    elif not PHONE_PATTERN.fullmatch(fields["phone"]):
        errors["phone"] = "연락처 형식이 맞지 않습니다. 예: 010-1234-5678"
    if not fields["address"]:
        errors["address"] = "배송지를 입력해 주세요."
    elif len(fields["address"]) > 200:
        errors["address"] = "배송지는 200자 이하로 입력해 주세요."
    if errors:
        return api_error("안내가 붙은 칸을 고쳐 주세요.", errors=errors)

    order_no = "SSD-" + secrets.token_hex(12).upper()  # 추측하기 어려운 주문번호
    db = get_db()
    with db:
        db.execute(
            """INSERT INTO orders (order_no, user_id, items, amount, shipping_fee,
                                   recipient, phone, address, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                order_no,
                g.user["id"],
                json.dumps(priced["items"], ensure_ascii=False),
                priced["amount"],
                priced["shipping"],
                fields["recipient"],
                fields["phone"],
                fields["address"],
                ORDER_PENDING,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
    first = priced["items"][0]["name"]
    others = len({i["code"] for i in priced["items"]}) - 1
    return jsonify(
        {
            "ok": True,
            "orderId": order_no,
            "amount": priced["amount"],
            "orderName": f"{first} 외 {others}건" if others > 0 else first,
            "customerName": g.user["name"],
            "customerEmail": g.user["email"],
        }
    )


def toss_confirm(payment_key, order_no, amount):
    """토스페이먼츠 결제 승인 API를 호출해 (응답 코드, 응답 본문)을 돌려준다."""
    auth = base64.b64encode(f"{TOSS_SECRET_KEY}:".encode()).decode()
    res = requests.post(
        TOSS_CONFIRM_URL,
        json={"paymentKey": payment_key, "orderId": order_no, "amount": amount},
        headers={"Authorization": f"Basic {auth}", "Idempotency-Key": order_no},
        timeout=30,
    )
    try:
        body = res.json()
    except ValueError:
        body = {}
    return res.status_code, body if isinstance(body, dict) else {}


@app.route("/api/confirm", methods=["POST"])
def api_confirm():
    if g.user is None:
        return api_error("로그인한 뒤 다시 시도해 주세요.", 401)
    if not toss_ready():
        return api_error(TOSS_KEY_MISSING, 503)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return api_error("결제 정보를 읽을 수 없습니다.")
    payment_key, order_no, amount = body.get("paymentKey"), body.get("orderId"), body.get("amount")
    if not isinstance(payment_key, str) or not payment_key or len(payment_key) > 200 or not isinstance(order_no, str):
        return api_error("결제 정보를 읽을 수 없습니다.")
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        return api_error("결제 금액을 읽을 수 없습니다.")

    db = get_db()
    order = db.execute("SELECT * FROM orders WHERE order_no = ?", (order_no,)).fetchone()
    # 다른 회원의 주문은 없는 주문과 똑같이 답한다.
    if order is None or order["user_id"] != g.user["id"]:
        return api_error("주문을 찾을 수 없습니다.", 404)
    receipt_url = url_for("receipt", order_no=order_no)
    if amount != order["amount"]:
        return api_error(f"결제 금액이 주문 금액과 다릅니다. {PENDING_NOTE}.")
    if order["status"] in PAID_STATUSES:
        return jsonify({"ok": True, "receiptUrl": receipt_url})  # 이미 끝난 주문은 다시 승인 요청하지 않는다.
    if order["status"] != ORDER_PENDING:
        return api_error("결제할 수 없는 주문입니다.")

    items = json.loads(order["items"])
    needed = {}
    for i in items:
        needed[i["code"]] = needed.get(i["code"], 0) + i["qty"]
    for code, qty in needed.items():
        p = find_product(code)
        if p is None or not p["can_buy"] or p["stock"] < qty:
            return api_error(f"재고가 부족하거나 주문할 수 없게 된 상품이 있습니다. {PENDING_NOTE}.", 409)

    try:
        status_code, result = toss_confirm(payment_key, order_no, amount)
    except requests.RequestException:
        return api_error(f"결제 승인 응답을 받지 못했습니다. {PENDING_NOTE}. 잠시 뒤 다시 시도해 주세요.", 502)

    approved = (
        status_code == 200
        and result.get("status") == "DONE"
        and result.get("orderId") == order_no
        and result.get("totalAmount") == order["amount"]
    )
    if not approved:
        reason = result.get("message") if isinstance(result.get("message"), str) else "결제가 승인되지 않았습니다."
        return api_error(f"{reason} {PENDING_NOTE}.")

    with db:
        changed = db.execute(
            "UPDATE orders SET status = ?, payment_key = ?, paid_at = ? WHERE order_no = ? AND status = ?",
            (ORDER_PAID, payment_key, datetime.now().isoformat(timespec="seconds"), order_no, ORDER_PENDING),
        ).rowcount
        if changed:  # 같은 승인 요청이 겹쳐 와도 재고는 한 번만 줄인다.
            for code, qty in needed.items():
                db.execute("UPDATE products SET stock = MAX(stock - ?, 0) WHERE code = ?", (qty, code))
    return jsonify({"ok": True, "receiptUrl": receipt_url})


@app.route("/checkout/success")
@login_required
def checkout_success():
    return render_template(
        "checkout_result.html",
        success=True,
        payment_key=request.args.get("paymentKey", ""),
        order_no=request.args.get("orderId", ""),
        amount=request.args.get("amount", ""),
        pending_note=PENDING_NOTE,
    )


@app.route("/checkout/fail")
@login_required
def checkout_fail():
    return render_template(
        "checkout_result.html",
        success=False,
        reason=request.args.get("message", "")[:200],
        pending_note=PENDING_NOTE,
    )


@app.route("/receipt/<order_no>")
@login_required
def receipt(order_no):
    row = get_db().execute(
        """SELECT o.*, u.name AS user_name, u.email AS user_email
           FROM orders o LEFT JOIN users u ON u.id = o.user_id WHERE o.order_no = ?""",
        (order_no,),
    ).fetchone()
    # 주문한 회원과 관리자만 본다. 다른 회원에게는 없는 주문과 똑같이 답한다.
    if row is None or (row["user_id"] != g.user["id"] and not g.user["is_admin"]):
        abort(404)
    return render_template("receipt.html", o=to_order(row), is_owner=row["user_id"] == g.user["id"])


@app.route("/images/<path:filename>")
def product_image(filename):
    """원본 images 폴더의 사진을 복사하지 않고 그대로 내보낸다."""
    return send_from_directory(IMAGES_DIR, filename)


@app.route("/uploads/<path:filename>")
def uploaded_image(filename):
    return send_from_directory(UPLOADS_DIR, filename)


# ---------- 회원가입 · 로그인 · 마이페이지 ----------

@app.route("/signup", methods=["GET", "POST"])
def signup():
    if g.user:
        return redirect(url_for("index"))
    if request.method == "GET":
        return render_template("auth/signup.html", form={}, errors={})

    name = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    confirm = request.form.get("password_confirm", "")
    form, errors = {"name": name, "email": email}, {}  # 비밀번호는 화면에 다시 채우지 않는다.

    if not name:
        errors["name"] = "이름을 입력해 주세요."
    elif len(name) > 50:
        errors["name"] = "이름은 50자 이하로 입력해 주세요."

    db = get_db()
    if not email:
        errors["email"] = "이메일을 입력해 주세요."
    elif len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
        errors["email"] = "이메일 형식이 맞지 않습니다. 예: name@example.com"
    elif db.execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
        errors["email"] = "이미 가입한 이메일입니다."

    if len(password) < PASSWORD_MIN:
        errors["password"] = f"비밀번호는 {PASSWORD_MIN}자 이상으로 입력해 주세요."
    elif len(password) > PASSWORD_MAX:
        errors["password"] = f"비밀번호는 {PASSWORD_MAX}자 이하로 입력해 주세요."

    if not confirm:
        errors["password_confirm"] = "비밀번호를 한 번 더 입력해 주세요."
    elif password != confirm:
        errors["password_confirm"] = "비밀번호와 비밀번호 확인이 서로 다릅니다."

    if errors:
        return render_template("auth/signup.html", form=form, errors=errors), 400

    try:
        with db:
            cur = db.execute(
                "INSERT INTO users (email, name, password_hash, is_admin, created_at) VALUES (?, ?, ?, 0, ?)",
                (email, name, generate_password_hash(password), datetime.now().isoformat(timespec="seconds")),
            )
    except sqlite3.IntegrityError:
        errors["email"] = "이미 가입한 이메일입니다."
        return render_template("auth/signup.html", form=form, errors=errors), 400

    start_session(cur.lastrowid)
    flash(f"{name}님, 회원가입을 마쳤습니다")
    return redirect(url_for("index"))


# 없는 이메일로 로그인할 때도 해시 계산을 한 번 해서 응답 시간 차이를 줄인다.
DUMMY_HASH = generate_password_hash(secrets.token_hex(16))


@app.route("/login", methods=["GET", "POST"])
def login():
    next_url = safe_next(request.values.get("next", ""))
    if g.user:
        return redirect(next_url or url_for("index"))
    if request.method == "GET":
        return render_template("auth/login.html", email="", error=None, next_url=next_url)

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    matched = check_password_hash(user["password_hash"] if user else DUMMY_HASH, password)
    if user is None or not matched:
        return render_template("auth/login.html", email=email, error=LOGIN_FAILED, next_url=next_url), 400

    start_session(user["id"])
    return redirect(next_url or url_for("index"))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/mypage")
@login_required
def mypage():
    rows = get_db().execute(
        "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC, rowid DESC", (g.user["id"],)
    ).fetchall()
    return render_template("auth/mypage.html", orders=[to_order(r) for r in rows])


# ---------- 상품 관리 화면 (관리자만 열 수 있다) ----------

def detect_image_kind(head):
    """파일 앞부분으로 실제 형식을 판별한다."""
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def read_form(is_new):
    """폼 값을 읽어 (화면에 다시 채울 값, 저장할 값, 칸별 안내, 사진)으로 돌려준다."""
    form = {k: request.form.get(k, "").strip() for k in ["code", *TEXT_FIELDS, *NUMBER_FIELDS]}
    data, errors = {}, {}

    if is_new:
        code = form["code"]
        if not code:
            errors["code"] = "상품코드를 입력해 주세요."
        elif not CODE_PATTERN.fullmatch(code):
            errors["code"] = "상품코드는 영문 대문자, 숫자, 하이픈(-)만 쓸 수 있습니다. (40자 이하)"
        elif find_product(code):
            errors["code"] = "이미 있는 상품코드입니다."
        data["code"] = code

    for key, label in (("brand", "브랜드"), ("name", "상품명")):
        if not form[key]:
            errors[key] = f"{label}을 입력해 주세요." if key == "name" else f"{label}를 입력해 주세요."
        data[key] = form[key]

    for key, label in NUMBER_FIELDS.items():
        raw = form[key]
        if not raw:
            errors[key] = f"{label}{'을' if key == 'volume_ml' else '를'} 입력해 주세요."
        elif not (raw.isascii() and raw.isdigit()):
            errors[key] = "숫자만 입력해 주세요. (쉼표, 단위, 소수점 없이)"
        elif len(raw) > 9:
            errors[key] = "숫자가 너무 큽니다. 9자리 이하로 입력해 주세요."
        elif key == "volume_ml" and int(raw) == 0:
            errors[key] = "용량은 1 이상으로 입력해 주세요."
        else:
            data[key] = int(raw)

    if form["status"] not in STATUSES:
        errors["status"] = "판매 상태를 골라 주세요."
    data["status"] = form["status"]

    for key in ("launch_plan", "ingredients", "test_status", "usage"):
        data[key] = form[key]

    upload = None
    file = request.files.get("image")
    if file and file.filename:
        ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
        content = file.read(MAX_IMAGE_BYTES + 1)
        kind = detect_image_kind(content[:16])
        if ext not in IMAGE_EXTENSIONS:
            errors["image"] = "JPG, PNG, WEBP 파일만 올릴 수 있습니다."
        elif len(content) > MAX_IMAGE_BYTES:
            errors["image"] = "사진은 3MB 이하만 올릴 수 있습니다."
        elif kind is None or kind != IMAGE_EXTENSIONS[ext]:
            errors["image"] = "파일 내용이 확장자와 맞지 않습니다. JPG, PNG, WEBP 사진을 올려 주세요."
        else:
            upload = (kind, content)

    return form, data, errors, upload


def save_upload(code, upload):
    """파일 이름은 올린 이름을 쓰지 않고 서버가 새로 정한다."""
    kind, content = upload
    UPLOADS_DIR.mkdir(exist_ok=True)
    filename = f"{code}-{secrets.token_hex(8)}.{SAVE_EXTENSION[kind]}"
    (UPLOADS_DIR / filename).write_bytes(content)
    return f"uploads/{filename}"


def remove_upload(image):
    """관리 화면에서 올린 사진만 지운다. 원본 images 폴더는 건드리지 않는다."""
    if image.startswith("uploads/"):
        path = UPLOADS_DIR / Path(image).name
        if path.is_file():
            path.unlink()


@app.route("/admin/products")
@admin_required
def admin_products():
    return render_template("admin/list.html", products=all_products())


@app.route("/admin/products/new", methods=["GET", "POST"])
@admin_required
def admin_product_new():
    if request.method == "GET":
        form = {"status": STATUS_PREORDER}
        return render_template("admin/form.html", is_new=True, form=form, errors={}, statuses=STATUSES, p=None)

    form, data, errors, upload = read_form(is_new=True)
    if errors:
        return render_template("admin/form.html", is_new=True, form=form, errors=errors, statuses=STATUSES, p=None), 400

    image = save_upload(data["code"], upload) if upload else ""
    db = get_db()
    try:
        with db:
            db.execute(
                """INSERT INTO products (code, brand, name, volume_ml, price, stock, status,
                                         launch_plan, ingredients, test_status, usage, image)
                   VALUES (:code, :brand, :name, :volume_ml, :price, :stock, :status,
                           :launch_plan, :ingredients, :test_status, :usage, :image)""",
                {**data, "image": image},
            )
    except sqlite3.IntegrityError:
        remove_upload(image)
        errors["code"] = "이미 있는 상품코드입니다."
        return render_template("admin/form.html", is_new=True, form=form, errors=errors, statuses=STATUSES, p=None), 400
    flash(f"‘{data['name']}’ 상품을 등록했습니다")
    return redirect(url_for("admin_products"))


@app.route("/admin/products/<code>/edit", methods=["GET", "POST"])
@admin_required
def admin_product_edit(code):
    p = find_product(code)
    if p is None:
        abort(404)
    if request.method == "GET":
        return render_template("admin/form.html", is_new=False, form=p, errors={}, statuses=STATUSES, p=p)

    form, data, errors, upload = read_form(is_new=False)
    form["code"] = code  # 상품코드는 주소에서만 받는다. 폼으로는 바꿀 수 없다.
    if errors:
        return render_template("admin/form.html", is_new=False, form=form, errors=errors, statuses=STATUSES, p=p), 400

    image = save_upload(code, upload) if upload else p["image"]
    db = get_db()
    with db:
        db.execute(
            """UPDATE products SET brand = :brand, name = :name, volume_ml = :volume_ml, price = :price,
                                   stock = :stock, status = :status, launch_plan = :launch_plan,
                                   ingredients = :ingredients, test_status = :test_status,
                                   usage = :usage, image = :image
               WHERE code = :code""",
            {**data, "image": image, "code": code},
        )
    if upload:
        remove_upload(p["image"])  # 바꾸기 전에 올렸던 사진
    flash(f"‘{data['name']}’ 상품을 고쳤습니다")
    return redirect(url_for("admin_products"))


@app.route("/admin/products/<code>/delete", methods=["POST"])
@admin_required
def admin_product_delete(code):
    p = find_product(code)
    if p is None:
        abort(404)
    db = get_db()
    with db:
        db.execute("DELETE FROM products WHERE code = ?", (code,))
    remove_upload(p["image"])
    flash(f"‘{p['name']}’ 상품을 삭제했습니다")
    return redirect(url_for("admin_products"))


# ---------- 관리자 요약 · 회원 목록 · 결제 내역 ----------

def paid_totals(db):
    marks = ",".join("?" * len(PAID_STATUSES))
    row = db.execute(
        f"SELECT COUNT(*) AS n, COALESCE(SUM(amount), 0) AS total FROM orders WHERE status IN ({marks})",
        PAID_STATUSES,
    ).fetchone()
    return row["n"], row["total"]


@app.route("/admin")
@admin_required
def admin_summary():
    db = get_db()
    paid_count, paid_total = paid_totals(db)
    low_stock = [p for p in all_products() if p["orderable"] and p["stock"] <= LOW_STOCK]
    return render_template(
        "admin/summary.html",
        product_count=db.execute("SELECT COUNT(*) FROM products").fetchone()[0],
        member_count=db.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        paid_count=paid_count,
        paid_total=paid_total,
        low_stock=low_stock,
        low_stock_limit=LOW_STOCK,
    )


@app.route("/admin/members")
@admin_required
def admin_members():
    # 비밀번호 해시는 꺼내지 않는다.
    members = get_db().execute("SELECT id, name, email, is_admin, created_at FROM users ORDER BY id").fetchall()
    return render_template("admin/members.html", members=members)


def to_order(row):
    o = dict(row)
    try:
        o["lines"] = [
            {
                "name": i["name"],
                "pack": PACK_LABELS.get(i.get("pack"), ""),
                "price": int(i["price"]),
                "qty": int(i["qty"]),
                "total": int(i["price"]) * int(i["qty"]),
            }
            for i in json.loads(o["items"])
        ]
        o["item_lines"] = [
            f"{l['name']}{' (' + l['pack'] + ')' if l['pack'] else ''} × {l['qty']}" for l in o["lines"]
        ]
    except (ValueError, KeyError, TypeError):
        o["lines"] = []
        o["item_lines"] = [o["items"]]
    o["subtotal"] = o["amount"] - o["shipping_fee"]
    o["can_ship"] = o["status"] in PAID_STATUSES
    return o


@app.route("/admin/orders")
@admin_required
def admin_orders():
    db = get_db()
    rows = db.execute(
        """SELECT o.*, u.name AS user_name, u.email AS user_email
           FROM orders o LEFT JOIN users u ON u.id = o.user_id
           ORDER BY o.created_at DESC, o.rowid DESC"""
    ).fetchall()
    paid_count, paid_total = paid_totals(db)
    return render_template(
        "admin/orders.html",
        orders=[to_order(r) for r in rows],
        paid_total=paid_total,
        shipping_statuses=SHIPPING_STATUSES,
    )


@app.route("/admin/orders/<order_no>/status", methods=["POST"])
@admin_required
def admin_order_status(order_no):
    db = get_db()
    order = db.execute("SELECT status FROM orders WHERE order_no = ?", (order_no,)).fetchone()
    if order is None:
        abort(404)
    new_status = request.form.get("status", "")
    if order["status"] not in PAID_STATUSES or new_status not in SHIPPING_STATUSES:
        abort(400)
    with db:
        db.execute("UPDATE orders SET status = ? WHERE order_no = ?", (new_status, order_no))
    flash(f"주문 {order_no}의 상태를 ‘{new_status}’로 바꿨습니다")
    return redirect(url_for("admin_orders"))


# ---------- 안내 화면 ----------

@app.errorhandler(404)
def not_found(error):
    return render_template("404.html"), 404


@app.errorhandler(400)
def bad_request(error):
    message = "요청을 확인할 수 없습니다. 화면을 새로 고친 뒤 다시 시도해 주세요."
    return render_template("error.html", message=message), 400


@app.errorhandler(403)
def forbidden(error):
    return render_template("error.html", message="관리자만 볼 수 있습니다"), 403


@app.errorhandler(413)
def too_large(error):
    message = "올린 파일이 너무 큽니다. 사진은 3MB 이하만 올릴 수 있습니다."
    return render_template("error.html", message=message), 413


@app.cli.command("make-admin")
@click.argument("email")
def make_admin(email):
    """가입한 회원을 관리자로 지정한다. 예: flask --app app make-admin name@example.com"""
    conn = connect()
    with conn:
        changed = conn.execute("UPDATE users SET is_admin = 1 WHERE email = ?", (email.strip().lower(),)).rowcount
    conn.close()
    click.echo(f"{email} 회원을 관리자로 지정했습니다." if changed else f"{email}로 가입한 회원이 없습니다.")


init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=True)
