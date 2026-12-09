import streamlit as st

# 🔧 [호환성 패치] streamlit-cookies-manager가 최신 Streamlit에서 사라진 st.cache를 사용하므로
#    st.cache_data로 대체해서 에러를 우회합니다 (라이브러리 코드 자체는 건드리지 않음)
if not hasattr(st, "cache"):
    st.cache = st.cache_data

from streamlit_cookies_manager import EncryptedCookieManager  # 🔐 30일 로그인 유지용 쿠키
import pandas as pd
import altair as alt  # 🔧 반복 문제 분석 섹션의 가로 막대 그래프용
import firebase_admin
from firebase_admin import credentials, firestore, storage
import json
from datetime import datetime, timedelta
import streamlit.components.v1 as components
import base64  # 🔐 구글 ID 토큰 해독용
from streamlit_oauth import OAuth2Component  # 🔐 구글 OAuth 로그인용
import io          # 엑셀 파일 생성용
import xlsxwriter  # 엑셀 파일 생성 및 이미지 삽입용
import requests    # 이미지 다운로드용
from PIL import Image, ImageOps  # 🖼️ 이미지 실제 크기 계산 및 자동 축소용
from PIL.ExifTags import TAGS, GPSTAGS  # 🔧 사진 GPS 좌표 추출용
import re  # 🔧 지도 URL에서 좌표 파싱용
import hmac  # 🔐 비밀번호 안전 비교용
from urllib.parse import quote, unquote  # 🔧 카카오맵 검색 링크용 URL 인코딩 / 저장소 파일 경로 해석용
import time  # ⏱️ 엑셀 생성 소요시간·시간 예산 관리용
import numbers  # 🔢 엑셀에 숫자 칸을 숫자로 기록하기 위한 타입 판별용
import threading  # 🧵 사진 동시 처리 시 메모리 보호(동시 작업 수 제한)용
from concurrent.futures import ThreadPoolExecutor, as_completed  # ⚡ 사진 병렬 처리용
from requests.adapters import HTTPAdapter  # ⚡ 병렬 다운로드용 연결 풀 확장

# 🏢 페이지 기본 설정
try:
    _page_icon = Image.open("dpfc.png")
except Exception:
    _page_icon = "📱"  # 아이콘 파일이 저장소에 없을 때를 대비한 안전장치

st.set_page_config(page_title="시설관리팀 운영 웹", page_icon=_page_icon, layout="wide")

# 🔄 st.data_editor 강제 리프레시를 위한 버전 관리 세션 상태 초기화
if "table_version" not in st.session_state:
    st.session_state.table_version = 0

# ---------------------------------------------------------
# 🍪 [신규] 30일 로그인 유지용 쿠키 매니저 초기화
COOKIE_PASSWORD = st.secrets.get("COOKIE_PASSWORD", "sisul2026-default-cookie-key")
cookies = EncryptedCookieManager(prefix="sisul2026_auth/", password=COOKIE_PASSWORD)
if not cookies.ready():
    st.stop()

LOGIN_PERSIST_DAYS = 30

# 🛡️ [보안 강화] 이중 보안 시스템: 1차 구글 로그인 + 2차 비밀번호 인증
if "google_auth" not in st.session_state:
    st.session_state.google_auth = False
if "pw_auth" not in st.session_state:
    st.session_state.pw_auth = False
if "user_email" not in st.session_state:
    st.session_state.user_email = ""

# 🍪 [신규] 세션이 새로 시작됐어도, 쿠키에 유효한 로그인 기록이 있으면 자동으로 복원
if not (st.session_state.google_auth and st.session_state.pw_auth):
    saved_expiry = cookies.get("auth_expiry")
    if saved_expiry:
        try:
            expiry_dt = datetime.fromisoformat(saved_expiry)
            if expiry_dt > datetime.now():
                st.session_state.google_auth = True
                st.session_state.pw_auth = True
                st.session_state.user_email = cookies.get("user_email", "")
        except Exception:
            pass

CLIENT_ID = st.secrets.get("GOOGLE_CLIENT_ID")
CLIENT_SECRET = st.secrets.get("GOOGLE_CLIENT_SECRET")
REDIRECT_URI = st.secrets.get("REDIRECT_URI")

# 🔐 운영 비밀번호: 소스코드 대신 Streamlit Secrets(APP_PASSWORD)에서 읽음 (미설정 시 기존 값으로 동작)
APP_PASSWORD = st.secrets.get("APP_PASSWORD", "sisul123!")


def check_password(pw):
    return hmac.compare_digest(str(pw).encode("utf-8"), str(APP_PASSWORD).encode("utf-8"))

# 🚨 구글 로그인 400 에러 방지용 안전장치
if not CLIENT_ID or not REDIRECT_URI:
    st.error("🚨 Streamlit Secrets(비밀키)를 읽어오지 못했습니다. 앱 우측 하단의 Settings -> Secrets 설정이 지워지지 않았는지 확인해 주세요.")
    st.stop()

# 구글 인증과 비밀번호 인증이 둘 다 통과되어야만 메인 화면이 열립니다.
if not (st.session_state.google_auth and st.session_state.pw_auth):
    st.markdown("<br><br><br>", unsafe_allow_html=True)
    col1, col2, col3 = st.columns([1, 1, 1])

    with col2:
        st.title("🔒 시설관리팀 운영 웹")
        st.markdown("---")

        # [1단계] 구글 계정 인증 단계
        if not st.session_state.google_auth:
            st.info("📢 1단계: 업무용 구글 계정으로 인증해주세요.")

            oauth2 = OAuth2Component(
                CLIENT_ID, CLIENT_SECRET,
                "https://accounts.google.com/o/oauth2/v2/auth",
                "https://oauth2.googleapis.com/token",
                "https://oauth2.googleapis.com/token",
                "https://oauth2.googleapis.com/revoke"
            )

            result = oauth2.authorize_button(
                name="Google 계정으로 계속하기",
                icon="https://www.google.com/favicon.ico",
                redirect_uri=REDIRECT_URI,
                scope="openid email profile",
                key="google_login",
                use_container_width=True
            )

            if result:
                id_token = result.get("token", {}).get("id_token")
                if id_token:
                    payload = id_token.split(".")[1]
                    payload += "=" * ((4 - len(payload) % 4) % 4)
                    decoded_payload = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
                    user_email = decoded_payload.get("email")

                    # 🎯 허가된 팀원 구글 이메일 명단 (화이트리스트)
                    allowed_emails = [
                        "sisul2026.qr@gmail.com",  # 본인 계정
                    ]

                    if user_email in allowed_emails:
                        st.session_state.user_email = user_email
                        st.session_state.google_auth = True
                        st.rerun()
                    else:
                        st.error(f"❌ 접속 권한이 없는 이메일 계정입니다. ({user_email})")

        # [2단계] 구글 인증 완료 후 비밀번호 입력 단계
        elif not st.session_state.pw_auth:
            st.success(f"👤 {st.session_state.user_email} 님, 1차 인증 성공")
            st.info("🔑 2단계: 시설관리팀 운영 비밀번호를 입력해주세요.")

            with st.form("pw_form"):
                password = st.text_input("비밀번호", type="password", placeholder="비밀번호 입력")
                keep_logged_in = st.checkbox(f"이 브라우저에서 {LOGIN_PERSIST_DAYS}일간 로그인 유지", value=True)
                if st.form_submit_button("최종 웹 접속하기", use_container_width=True):
                    if check_password(password):
                        st.session_state.pw_auth = True

                        # 🍪 [신규] 로그인 유지 체크 시 쿠키에 30일짜리 인증 정보 저장
                        if keep_logged_in:
                            expiry = (datetime.now() + timedelta(days=LOGIN_PERSIST_DAYS)).isoformat()
                            cookies["auth_expiry"] = expiry
                            cookies["user_email"] = st.session_state.user_email
                            cookies.save()

                        st.success("✅ 이중 인증 완료! 잠시 후 화면을 불러옵니다...")
                        st.rerun()
                    else:
                        st.error("❌ 비밀번호가 일치하지 않습니다.")

    st.stop()
# ---------------------------------------------------------

# 🛡️ [단축키 방패] C키 팝업 창 방지
components.html(
    """
    <script>
    function blockCacheShortcut(e) {
        if (e.key === 'c' || e.key === 'C') {
            const activeTag = window.parent.document.activeElement ? window.parent.document.activeElement.tagName.toLowerCase() : '';
            if (activeTag === 'input' || activeTag === 'textarea') return;
            if (e.ctrlKey || e.metaKey) return;

            e.stopImmediatePropagation();
            e.stopPropagation();
            e.preventDefault();
        }
    }
    window.parent.document.addEventListener('keydown', blockCacheShortcut, true);
    window.parent.document.addEventListener('keypress', blockCacheShortcut, true);
    window.parent.document.addEventListener('keyup', blockCacheShortcut, true);
    window.addEventListener('keydown', blockCacheShortcut, true);
    window.addEventListener('keypress', blockCacheShortcut, true);
    window.addEventListener('keyup', blockCacheShortcut, true);
    </script>
    """,
    height=0, width=0
)

# 💓 [해결방법 1] 세션 만료 방지
components.html(
    """
    <script>
    setInterval(function() {
        fetch(window.parent.location.href, { method: 'HEAD', cache: 'no-store' });
        console.log("서버 세션 연장 핑(Ping) 전송 완료");
    }, 180000);
    </script>
    """,
    height=0, width=0
)

# 🔧 사진 파일에서 GPS 좌표(위도, 경도) 추출하는 함수 (최신/구버전 방식 둘 다 시도 + 실패 사유 반환)
def extract_gps_from_image(file_bytes):
    try:
        image = Image.open(io.BytesIO(file_bytes))

        gps_ifd = None

        # 방법 1: 최신 Pillow 권장 방식 (getexif + GPS 전용 IFD)
        try:
            exif = image.getexif()
            gps_ifd = exif.get_ifd(0x8825) or None
        except Exception:
            gps_ifd = None

        # 방법 2: 방법 1이 실패하면 구버전 호환 방식으로 재시도
        if not gps_ifd:
            try:
                legacy_exif = image._getexif()
                if legacy_exif:
                    for tag_id, value in legacy_exif.items():
                        if TAGS.get(tag_id, tag_id) == "GPSInfo":
                            gps_ifd = value
                            break
            except Exception:
                pass

        if not gps_ifd:
            return None, "이 사진에서 EXIF/GPS 데이터를 찾을 수 없습니다 (촬영 시 위치 서비스가 꺼져 있었거나, 전송 과정에서 메타데이터가 삭제됐을 수 있습니다)"

        gps_info = {GPSTAGS.get(k, k): v for k, v in gps_ifd.items()}

        if "GPSLatitude" not in gps_info or "GPSLongitude" not in gps_info:
            return None, "GPS 태그는 있지만 위도/경도 값이 없습니다"

        def to_decimal(dms, ref):
            degrees, minutes, seconds = dms
            decimal = float(degrees) + float(minutes) / 60 + float(seconds) / 3600
            if ref in ["S", "W"]:
                decimal = -decimal
            return decimal

        lat = to_decimal(gps_info["GPSLatitude"], gps_info.get("GPSLatitudeRef", "N"))
        lng = to_decimal(gps_info["GPSLongitude"], gps_info.get("GPSLongitudeRef", "E"))
        return (lat, lng), "성공"
    except Exception as e:
        return None, f"이미지 처리 중 오류: {e}"


# 🔧 좌표를 카카오맵 링크로 만드는 함수 (표의 '📍 지도 보기' 클릭 시 카카오맵으로 열림)
def build_kakao_link(lat, lng, label="현장점검위치"):
    return f"https://map.kakao.com/link/map/{quote(label)},{lat},{lng}"


# 🔧 저장된 지도 링크(카카오맵/구글맵 형식) 또는 순수 좌표 텍스트에서 좌표만 다시 뽑아내는 함수
def extract_latlng_from_maps_url(url):
    if not url:
        return None
    text = str(url).strip()
    # 1) 카카오맵 링크 형식: /link/map/이름,위도,경도
    match = re.search(r"/link/map/[^,]*,([-\d.]+),([-\d.]+)", text)
    if match:
        return float(match.group(1)), float(match.group(2))
    # 2) (과거에 저장된) 구글맵 검색 링크 형식: query=위도,경도
    match = re.search(r"query=([-\d.]+)\s*,\s*([-\d.]+)", text)
    if match:
        return float(match.group(1)), float(match.group(2))
    # 3) 카카오맵/네이버지도 등에서 복사한 "위도, 경도" 순수 텍스트 형식
    match = re.match(r"^\s*(-?\d{1,3}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)\s*$", text)
    if match:
        return float(match.group(1)), float(match.group(2))
    return None


# 🙈 이름 마스킹: "김재영,김민석" → "김*영,김*석" (쉼표/공백/슬래시로 구분된 여러 명 지원)
def mask_one_name(name):
    name = str(name).strip()
    n = len(name)
    if n <= 1:
        return name
    if n == 2:
        return name[0] + "*"
    return name[0] + "*" * (n - 2) + name[-1]


def mask_names(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return value
    text = str(value)
    if not text.strip():
        return value
    return re.sub(r"[가-힣A-Za-z]+", lambda m: mask_one_name(m.group(0)), text)


# 🙈 자유 입력 칸(점검내용/결과/비고)에 섞여 들어간 전화번호·주민번호·이메일 마스킹 (내보내기 파일용)
_RRN_RE = re.compile(r"(?<!\d)\d{6}[-\s]?[1-4]\d{6}(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(01[016789]|0[2-6]\d?)[-.\s]?(\d{3,4})[-.\s]?(\d{4})(?!\d)")
_EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def mask_sensitive_text(value):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return value
    text = str(value)
    text = _RRN_RE.sub("******-*******", text)
    text = _PHONE_RE.sub(lambda m: f"{m.group(1)}-****-{m.group(3)}", text)
    text = _EMAIL_RE.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    return text


# 🖼️ 업로드 사진의 EXIF(촬영 위치·기기정보 등) 제거 — GPS는 업로드 전에 이미 읽어 위치 칸에만 사용
def strip_exif_to_jpeg(file_bytes):
    try:
        img = Image.open(io.BytesIO(file_bytes))
        img = ImageOps.exif_transpose(img)
        if img.mode != "RGB":
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90)
        return buf.getvalue()
    except Exception:
        return file_bytes


def parse_timestamp(ts_str):
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(str(ts_str), fmt)
        except ValueError:
            pass
    return datetime.now()

# 1. Firebase 인증 및 초기화
if not firebase_admin._apps:
    try:
        key_dict = json.loads(st.secrets["textkey"])
        cred = credentials.Certificate(key_dict)
        firebase_admin.initialize_app(cred, {
            'storageBucket': 'sisul-2026.firebasestorage.app'
        })
    except Exception as e:
        st.error(f"보안키 인증 실패: Streamlit Secrets 설정을 확인하세요. ({e})")

db = firestore.client()
bucket = storage.bucket()


# 📝 접속·열람·반출 기록 (개인정보 안전성 확보조치: 접속기록 보관)
def log_access(action, detail=""):
    try:
        db.collection("access_log").add({
            "시각": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "계정": st.session_state.get("user_email", ""),
            "행위": action,
            "상세": detail,
        })
    except Exception:
        pass


if not st.session_state.get("login_logged"):
    log_access("로그인(세션 시작)")
    st.session_state.login_logged = True

# ==========================================================
# ⚡ [신규] 사진 포함 엑셀 고속 생성
#   · 원본(수 MB)을 매번 받지 않고, 한 번 만들어 둔 작은 썸네일(수십 KB)을 재사용 → 두 번째부터 매우 빠름
#   · 썸네일은 저장소의 infra_photos_thumb/ 폴더에 '비공개'로 저장 (원본 사진·표·삭제 기능에는 영향 없음)
#   · 여러 장을 동시에 받고, JPEG는 축소 상태로 읽어서 변환 속도·메모리를 크게 줄임
#   · 시간이 너무 오래 걸리면 만들어 둔 썸네일까지만 저장하고 멈춤 → 같은 버튼을 다시 누르면 이어서 진행
# ==========================================================
THUMB_PREFIX = "infra_photos_thumb/"
THUMB_MAX_EDGE = 480         # 썸네일 긴 변 최대 픽셀
THUMB_QUALITY = 70           # 썸네일 JPEG 품질
FETCH_WORKERS = 12           # 동시에 사진을 받는 개수 (메모리 절약을 위해 너무 크게 하지 않음)
UPLOAD_WORKERS = 6           # 새 썸네일을 저장소에 올리는 동시 작업 수
SLOW_PATH_BUDGET_SEC = 150   # 원본에서 썸네일을 새로 만드는 작업의 시간 예산(초). 넘으면 보류 → 다시 누르면 이어서
EXCEL_MAX_PHOTOS_PER_ROW = 5     # 한 행의 사진 열에 세로로 쌓는 사진 최대 장수 (넘는 사진은 '추가 사진' 시트로)
EXCEL_TOTAL_PHOTO_CAP = 1200     # 엑셀 한 파일에 넣는 사진 최대 장수 (넘으면 행 단위로 끊고 다음 시작 번호를 안내)
EXCEL_SLOT_PX = 120              # 사진 1장이 차지하는 행 높이(px)
EXCEL_MAX_ROW_PX = 540           # 엑셀 행 높이 상한(409pt) 안쪽으로 제한
EXCEL_PHOTO_COL_CHARS = 35       # 사진 열 너비(글자 수 기준)
EXCEL_EXTRA_SHEET_NAME = "추가 사진"   # 한 행에 5장을 넘는 사진을 담는 시트 이름
EXCEL_EXTRA_ROW_PX = 170         # '추가 사진' 시트에서 사진 1장이 차지하는 행 높이(px)
EXCEL_EXTRA_COL_CHARS = 45       # '추가 사진' 시트의 사진 열 너비(글자 수 기준)
RESAMPLE_LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
_DECODE_SLOTS = threading.BoundedSemaphore(4)  # 큰 사진을 동시에 '펼치는' 작업은 4개로 제한 (서버 메모리 보호)


def blob_name_from_url(url):
    """사진 URL → 저장소 안의 파일 경로 (예: infra_photos/abc.jpg). 이 앱 저장소 사진이 아니면 None"""
    marker = f"{bucket.name}/"
    if not url or marker not in url:
        return None
    name = url.split(marker, 1)[1].split("?", 1)[0]
    if name.startswith("o/") and "/v0/b/" in url:  # firebasestorage.googleapis.com/v0/b/버킷/o/경로 형식 대응
        name = name[2:]
    return unquote(name) or None


def thumb_name_for_blob_name(blob_name):
    """원본 경로 → 썸네일 경로 (infra_photos/abc.png → infra_photos_thumb/abc.jpg). 이 앱 사진 폴더가 아니면 None"""
    prefix = "infra_photos/"
    if not blob_name or not blob_name.startswith(prefix):
        return None
    base = blob_name[len(prefix):]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    return f"{THUMB_PREFIX}{stem}.jpg" if stem else None


def _widen_storage_pool(size=32):
    """사진을 동시에 받을 때 연결 풀 부족으로 느려지지 않도록 저장소 연결 풀을 키움 (실패해도 무시)"""
    try:
        bucket.client._http.mount("https://", HTTPAdapter(pool_connections=size, pool_maxsize=size))
    except Exception:
        pass


def _shutdown_now(pool):
    """남은 대기 작업을 취소하고 즉시 종료 (사용자가 화면을 닫거나 새로 누른 경우 등)"""
    try:
        pool.shutdown(wait=False, cancel_futures=True)
    except TypeError:
        pool.shutdown(wait=False)


def _fetch_original_bytes(url, blob_name):
    """원본 사진 내려받기: 저장소 직접 접근(공개/비공개 무관) → 실패 시 공개 URL로 재시도"""
    if blob_name:
        try:
            return bucket.blob(blob_name).download_as_bytes(timeout=60)
        except Exception as e:
            if type(e).__name__ == "NotFound":  # 저장소에 파일 자체가 없음 → 공개 URL로 다시 시도해도 소용없음
                raise FileNotFoundError("저장소에 파일이 없음(삭제된 사진)")
    resp = requests.get(url, timeout=(5, 40))
    if resp.status_code == 404:
        raise FileNotFoundError("저장소에 파일이 없음(삭제된 사진)")
    resp.raise_for_status()
    return resp.content


def _make_thumbnail(raw_bytes):
    """원본 바이트 → (썸네일 JPEG 바이트, 가로px, 세로px). JPEG는 처음부터 축소된 크기로 읽어 속도·메모리를 크게 줄임"""
    img = Image.open(io.BytesIO(raw_bytes))
    try:
        img.draft("RGB", (THUMB_MAX_EDGE, THUMB_MAX_EDGE))
    except Exception:
        pass
    img = ImageOps.exif_transpose(img)  # 촬영 방향(EXIF)대로 세워 저장 → 세로 사진이 옆으로 눕지 않음
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")
    img.thumbnail((THUMB_MAX_EDGE, THUMB_MAX_EDGE), RESAMPLE_LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=THUMB_QUALITY)
    return buf.getvalue(), img.size[0], img.size[1]


def _fetch_photo_thumb(url, deadline):
    """사진 1장의 썸네일 확보 (스레드에서 실행, 예외를 밖으로 던지지 않음).
    source: cache(저장돼 있던 썸네일) / made(원본에서 새로 생성) / deferred(시간 예산 초과로 보류) / fail(실패)"""
    res = {"url": url, "data": None, "w": 0, "h": 0, "source": "fail", "cache_name": None, "error": ""}
    try:
        blob_name = blob_name_from_url(url)
        thumb_name = thumb_name_for_blob_name(blob_name)
        # 1) 저장해 둔 썸네일이 있으면 그걸 사용 (원본의 수십 분의 일 크기 → 매우 빠름)
        if thumb_name:
            try:
                data = bucket.blob(thumb_name).download_as_bytes(timeout=20)
                w, h = Image.open(io.BytesIO(data)).size
                res.update(data=data, w=w, h=h, source="cache")
                return res
            except Exception:
                pass  # 없거나 읽기 실패 → 아래에서 원본으로 새로 만든다
        # 2) 처음 1회: 원본에서 썸네일 생성 (시간 예산을 넘겼으면 이번엔 건너뜀)
        if time.monotonic() > deadline:
            res["source"] = "deferred"
            return res
        raw = _fetch_original_bytes(url, blob_name)
        with _DECODE_SLOTS:
            data, w, h = _make_thumbnail(raw)
        raw = None  # 원본 바이트는 바로 해제
        res.update(data=data, w=w, h=h, source="made", cache_name=thumb_name)
    except Exception as e:
        res["error"] = f"{type(e).__name__}: {e}"[:120]
    return res


def _save_thumb_to_storage(thumb_name, data):
    """새로 만든 썸네일을 저장소에 비공개로 저장 (실패해도 엑셀 생성에는 영향 없음)"""
    try:
        bucket.blob(thumb_name).upload_from_string(data, content_type="image/jpeg", timeout=30)
        return True
    except Exception:
        return False


def delete_photo_with_thumb(blob_name):
    """사진 삭제 시 원본과 (있다면) 엑셀용 썸네일을 함께 삭제 — 지운 사진의 축소본이 저장소에 남지 않도록"""
    try:
        bucket.blob(blob_name).delete()
    except Exception:
        pass
    thumb_name = thumb_name_for_blob_name(unquote(str(blob_name).split("?", 1)[0]))
    if thumb_name:
        try:
            bucket.blob(thumb_name).delete()
        except Exception:
            pass


def _excel_text(v):
    """엑셀 칸에 쓸 글자로 변환 (빈 값은 'nan'/'None'이 아니라 빈 칸으로)"""
    if v is None:
        return ""
    try:
        if pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return str(v)


def _no_int(v):
    """NO 칸 값을 정수로 바꿈 (비어 있거나 숫자가 아니면 None)"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(f) else int(f)


def _fill_next_excel_start():
    """'다음 구간 번호 채우기' 버튼용: 시작 번호 입력칸을 이어서 받을 번호로 바꿈 (끝 번호는 그대로 둠)"""
    nxt = st.session_state.get("excel_next_no")
    if nxt:
        st.session_state["xl_range_start"] = int(nxt)


def build_excel_with_photos(rows_df, headers, photo_col_name, full_photos_by_id, sensitive_cols, progress_cb=None):
    """사진 포함 엑셀(.xlsx) 생성. 반환: (엑셀 바이트, 통계 dict).
    · 한 행의 사진 5장까지는 사진 열에 세로로, 5장을 넘는 사진은 같은 파일의 '추가 사진' 시트에 한 장씩 담아 빠지는 사진이 없게 함
    · 파일 전체 사진 한도에 닿으면 '행 단위'로 끊고, 이어서 받을 시작 번호(next_no)를 통계로 알려줌
    Streamlit(st.*)은 호출하지 않고, 진행 상황은 progress_cb(phase, done, total)로만 알린다."""
    t0 = time.monotonic()
    notify = progress_cb or (lambda phase, done, total: None)

    # 1) 행마다 엑셀에 넣을 사진 목록 결정
    #    · 파일 전체 한도에 닿으면 그 행부터는 다음 파일로 넘긴다 (행을 반쯤만 담지 않음)
    all_rows = rows_df
    row_all_urls = []
    used = capped = 0
    for _, row in all_rows.iterrows():
        urls = list(full_photos_by_id.get(str(row.get("doc_id", "")), []))
        if not urls and photo_col_name:
            cell = row.get(photo_col_name, "")
            single = cell[0] if isinstance(cell, list) and cell else cell
            if isinstance(single, str) and single.startswith("http"):
                urls = [single]
        if row_all_urls and used + len(urls) > EXCEL_TOTAL_PHOTO_CAP:
            break
        if len(urls) > EXCEL_TOTAL_PHOTO_CAP:  # 한 행만으로 한도를 넘는 극단적인 경우 (행을 나눌 수 없어 잘라냄)
            capped += len(urls) - EXCEL_TOTAL_PHOTO_CAP
            urls = urls[:EXCEL_TOTAL_PHOTO_CAP]
        used += len(urls)
        row_all_urls.append(urls)
    included = len(row_all_urls)
    rows_cut = len(all_rows) - included
    rows_df = all_rows.iloc[:included]
    row_urls = [u[:EXCEL_MAX_PHOTOS_PER_ROW] for u in row_all_urls]
    row_extra = [u[EXCEL_MAX_PHOTOS_PER_ROW:] for u in row_all_urls]

    no_list = [_no_int(v) for v in rows_df["NO"]] if "NO" in rows_df.columns else []
    first_no = next((n for n in no_list if n is not None), None)
    last_no = next((n for n in reversed(no_list) if n is not None), None)
    next_no = None
    if rows_cut and "NO" in all_rows.columns:
        next_no = _no_int(all_rows["NO"].iloc[included])
        if next_no is None and last_no is not None:
            next_no = last_no + 1

    # 2) 사진 썸네일 확보 — 여러 장 동시 처리 (새로 만든 썸네일은 저장소에 올려 두었다가 다음에 재사용)
    unique_urls = list(dict.fromkeys(u for urls in row_all_urls for u in urls))
    results = {}
    upload_futs = []
    if unique_urls:
        _widen_storage_pool()
        deadline = time.monotonic() + SLOW_PATH_BUDGET_SEC
        fetch_pool = ThreadPoolExecutor(max_workers=FETCH_WORKERS)
        upload_pool = ThreadPoolExecutor(max_workers=UPLOAD_WORKERS)
        try:
            futures = [fetch_pool.submit(_fetch_photo_thumb, u, deadline) for u in unique_urls]
            total = len(futures)
            for done, fut in enumerate(as_completed(futures), start=1):
                res = fut.result()
                results[res["url"]] = res
                if res["source"] == "made" and res["cache_name"]:
                    upload_futs.append(upload_pool.submit(_save_thumb_to_storage, res["cache_name"], res["data"]))
                if done % 4 == 0 or done == total:
                    notify("photos", done, total)
            fetch_pool.shutdown(wait=True)
            upload_pool.shutdown(wait=True)  # 새 썸네일 저장이 끝날 때까지 잠깐 대기
        except BaseException:
            _shutdown_now(fetch_pool)
            _shutdown_now(upload_pool)
            raise
    saved = sum(1 for f in upload_futs if f.done() and not f.cancelled() and f.result())

    # 3) 엑셀 조립
    notify("excel", 0, 0)
    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {"in_memory": True})
    ws = workbook.add_worksheet("점검이력대장")
    header_fmt = workbook.add_format({"bold": True, "bg_color": "#D3D3D3", "border": 1, "align": "center", "valign": "vcenter"})
    cell_fmt = workbook.add_format({"border": 1, "valign": "vcenter"})
    link_fmt = workbook.add_format({"border": 1, "valign": "vcenter", "font_color": "blue", "underline": 1})

    for ci, h in enumerate(headers):
        ws.write_string(0, ci, str(h), header_fmt)
        ws.set_column(ci, ci, 15)
    photo_col_idx = headers.index(photo_col_name) if photo_col_name in headers else -1
    if photo_col_idx != -1:
        ws.set_column(photo_col_idx, photo_col_idx, EXCEL_PHOTO_COL_CHARS)
    col_px = int(EXCEL_PHOTO_COL_CHARS * 7 + 5)

    def _missing_text(url_list):
        """사진을 못 넣은 칸에 적을 안내 문구"""
        if all(results.get(u, {}).get("source") == "deferred" for u in url_list):
            return "(사진 준비 중 — 같은 버튼을 다시 누르면 포함됩니다)"
        return "사진 로드 실패"

    placed = 0
    for r, (_, row) in enumerate(rows_df.iterrows()):
        xr = r + 1
        urls = row_urls[r]
        n = max(len(urls), 1)
        row_px = min(EXCEL_SLOT_PX * n, EXCEL_MAX_ROW_PX)  # 사진 수에 맞춰 행 높이 자동 조정
        ws.set_row(xr, row_px * 0.75)
        slot_h = row_px / n

        for ci, col_name in enumerate(headers):
            if ci == photo_col_idx:
                ws.write_blank(xr, ci, None, cell_fmt)
                ok = 0
                for i, u in enumerate(urls):
                    res = results.get(u)
                    if res and res["data"]:
                        scale = min((col_px - 10) / res["w"], (slot_h - 10) / res["h"], 1.0)
                        try:
                            ws.insert_image(xr, ci, f"photo_{xr}_{i}.jpg", {
                                "image_data": io.BytesIO(res["data"]),
                                "x_scale": scale, "y_scale": scale,
                                "x_offset": 5, "y_offset": 5 + i * slot_h,
                                "object_position": 1,
                                "description": "현장 사진",
                            })
                            ok += 1
                        except Exception:  # 형식이 깨진 이미지 한 장 때문에 전체 엑셀이 실패하지 않도록
                            res["data"], res["source"], res["error"] = None, "fail", "이미지 형식 오류"
                placed += ok
                if urls and ok == 0:
                    ws.write_string(xr, ci, _missing_text(urls), cell_fmt)
                continue

            v = row.get(col_name, "")
            if isinstance(v, numbers.Real) and not isinstance(v, bool) and not pd.isna(v):
                ws.write_number(xr, ci, v, cell_fmt)
                continue
            text = _excel_text(v)
            if col_name in sensitive_cols:
                text = mask_sensitive_text(text)  # 전화번호·주민번호·이메일 자동 마스킹
            if text.startswith(("http://", "https://")) and len(text) <= 2000:
                if ws.write_url(xr, ci, text, link_fmt, string=text) != 0:  # 지도 링크는 클릭 가능한 링크로
                    ws.write_string(xr, ci, text, cell_fmt)
            else:
                ws.write_string(xr, ci, text, cell_fmt)  # '='로 시작하는 글이 수식으로 오인되지 않도록 문자열로 기록

    # 3-2) 한 행에 사진이 5장을 넘으면, 6번째부터는 '추가 사진' 시트에 한 장씩 (NO로 어느 행 사진인지 찾을 수 있음)
    extra_total = sum(len(x) for x in row_extra)
    if extra_total:
        ws2 = workbook.add_worksheet(EXCEL_EXTRA_SHEET_NAME)
        label_cols = [h for h in headers if any(k in str(h) for k in ("하천", "지역", "시설명"))]
        date_col = next((h for h in headers if "점검일" in str(h)), None)
        for ci, (h, w) in enumerate(zip(["NO", "시설", "점검일", "사진 순번", "사진"], [8, 32, 12, 12, EXCEL_EXTRA_COL_CHARS])):
            ws2.write_string(0, ci, h, header_fmt)
            ws2.set_column(ci, ci, w)
        ws2.freeze_panes(1, 0)
        col2_px = int(EXCEL_EXTRA_COL_CHARS * 7 + 5)
        x2 = 0
        for r, (_, row) in enumerate(rows_df.iterrows()):
            for j, u in enumerate(row_extra[r]):
                x2 += 1
                ws2.set_row(x2, EXCEL_EXTRA_ROW_PX * 0.75)
                no_v = _no_int(row.get("NO"))
                if no_v is not None:
                    ws2.write_number(x2, 0, no_v, cell_fmt)
                else:
                    ws2.write_blank(x2, 0, None, cell_fmt)
                label = " · ".join(t for t in (_excel_text(row.get(c, "")) for c in label_cols) if t)
                ws2.write_string(x2, 1, label, cell_fmt)
                ws2.write_string(x2, 2, _excel_text(row.get(date_col, "")) if date_col else "", cell_fmt)
                ws2.write_string(x2, 3, f"{EXCEL_MAX_PHOTOS_PER_ROW + j + 1}번째", cell_fmt)
                ws2.write_blank(x2, 4, None, cell_fmt)
                res = results.get(u)
                inserted = False
                if res and res["data"]:
                    scale = min((col2_px - 10) / res["w"], (EXCEL_EXTRA_ROW_PX - 10) / res["h"], 1.0)
                    try:
                        ws2.insert_image(x2, 4, f"extra_{x2}.jpg", {
                            "image_data": io.BytesIO(res["data"]),
                            "x_scale": scale, "y_scale": scale,
                            "x_offset": 5, "y_offset": 5,
                            "object_position": 1,
                            "description": "현장 사진(추가)",
                        })
                        inserted = True
                        placed += 1
                    except Exception:
                        res["data"], res["source"], res["error"] = None, "fail", "이미지 형식 오류"
                if not inserted:
                    ws2.write_string(x2, 4, _missing_text([u]), cell_fmt)

    workbook.close()

    counts = {"cache": 0, "made": 0, "deferred": 0, "fail": 0}
    for res in results.values():
        counts[res["source"]] = counts.get(res["source"], 0) + 1
    first_error = next((r["error"] for r in results.values() if r["source"] == "fail" and r["error"]), "")
    stats = {
        "rows": included, "rows_total": len(all_rows), "rows_cut": rows_cut,
        "first_no": first_no, "last_no": last_no, "next_no": next_no,
        "placed": placed, "extra": extra_total,
        "cache": counts["cache"], "made": counts["made"], "saved": saved,
        "deferred": counts["deferred"], "failed": counts["fail"],
        "capped": capped,
        "first_error": first_error, "elapsed": time.monotonic() - t0,
    }
    return output.getvalue(), stats


st.title("📱 시설관리팀 운영 웹")
st.markdown("---")

# ☁️ 좌측 사이드바 용량 표시 및 사용자 로그아웃
with st.sidebar:
    st.success(f"✅ 접속자: {st.session_state.user_email}")
    if st.button("🚪 안전 로그아웃", use_container_width=True):
        log_access("로그아웃")
        st.session_state.login_logged = False
        st.session_state.google_auth = False
        st.session_state.pw_auth = False
        st.session_state.user_email = ""
        # 🍪 [신규] 로그아웃 시 30일 유지 쿠키도 함께 삭제
        cookies["auth_expiry"] = ""
        cookies["user_email"] = ""
        cookies.save()
        st.rerun()
    st.markdown("---")

    # 🙈 [신규] 개인정보 보호: 점검자(직원) 이름 가리기 (기본 켜짐)
    mask_toggle_value = st.toggle(
        "🙈 점검자 이름 가리기",
        value=True,
        key="mask_inspector_toggle",
        help="켜면 표·CSV·엑셀에서 점검자 이름이 '김*석'처럼 표시됩니다. 원본 이름은 DB에 그대로 보관됩니다.",
    )
    if mask_toggle_value:
        st.session_state.unmask_ok = False
        mask_inspector_on = True
    elif st.session_state.get("unmask_ok"):
        mask_inspector_on = False
    else:
        mask_inspector_on = True
        st.caption("🔒 이름을 보려면 운영 비밀번호를 다시 입력하세요.")
        _unmask_pw = st.text_input("비밀번호 재확인", type="password", key="unmask_pw")
        if _unmask_pw:
            if check_password(_unmask_pw):
                st.session_state.unmask_ok = True
                log_access("점검자 이름 가리기 해제")
                st.rerun()
            else:
                st.error("비밀번호가 일치하지 않습니다.")
    st.markdown("---")

    st.subheader("☁️ 클라우드 저장소 상태")
    try:
        blobs = bucket.list_blobs()
        total_bytes = sum(blob.size for blob in blobs if blob.size is not None)
        used_mb = round(total_bytes / (1024 * 1024), 1)
        total_mb = 5120.0
        left_mb = round(total_mb - used_mb, 1)
        usage_percent = min(used_mb / total_mb, 1.0)

        st.metric(label="사진 저장소 사용량", value=f"{used_mb} MB", delta=f"남은 무료 용량: {left_mb} MB (총 5GB)", delta_color="normal")
        st.progress(usage_percent, text=f"사용률: {usage_percent * 100:.3f}%")
        st.caption("※ 텍스트 데이터(Firestore)는 용량이 매우 적어 과금될 확률이 사실상 0%입니다.")
    except Exception as e:
        st.error(f"용량 정보를 불러올 수 없습니다. ({e})")

# 클라우드 DB에서 열 순서 불러오기
settings_ref = db.collection("system").document("settings")
settings_snap = settings_ref.get()

if not settings_snap.exists:
    initial_order = ["점검일", "사업처", "하천,지역", "시설물 종류", "시설명", "시설물 위치", "점검유형", "점검자", "점검내용", "점검결과", "현장 사진", "상태", "비고"]
    settings_ref.set({"column_order": initial_order})
    col_order = initial_order
else:
    col_order = settings_snap.to_dict().get("column_order", [])

# 2. Firebase 데이터 불러오기
# 🔧 [비용 수정] ttl=3초였던 걸 60초로 늘림 — 위젯 조작(슬라이더/선택창 등)마다 전체 컬렉션을
#    재조회하면서 Firestore 읽기 비용이 과도하게 발생하던 문제의 핵심 원인이었음.
#    저장/수정 버튼을 누르면 st.cache_data.clear()로 즉시 갱신되므로, 평상시 조회 주기를
#    늘려도 "내가 방금 저장한 내용이 안 보이는" 문제는 생기지 않음.
@st.cache_data(ttl=60)
def load_infra_data():
    docs = db.collection("infra_management").stream()
    data_list = []

    for doc in docs:
        d = doc.to_dict()
        d["doc_id"] = doc.id

        for k, v in d.items():
            if isinstance(v, list):
                d[k] = v[0] if len(v) > 0 else None

        data_list.append(d)

    if not data_list:
        return pd.DataFrame([{"doc_id": "sample1", "점검일": "2026-02-25", "사업처": "서부", "하천,지역": "진천천", "시설물 종류": "스마트맨홀", "시설명": "진천 1번 맨홀", "시설물 위치": "", "점검유형": "일상점검", "점검자": "관리자", "점검내용": "스마트 맨홀 철거", "점검결과": "철거 완료", "현장 사진": "", "상태": "정상", "비고": "", "등록일시": "2026-01-01 00:00:00"}])

    df_temp = pd.DataFrame(data_list)
    if "등록일시" not in df_temp.columns:
        df_temp["등록일시"] = "2000-01-01 00:00:00"
    df_temp["등록일시"] = df_temp["등록일시"].fillna("2000-01-01 00:00:00")
    return df_temp.sort_values("등록일시", ascending=True).reset_index(drop=True)

df = load_infra_data()

# 중복 방지 청소
if "NO" in df.columns:
    df = df.drop(columns=["NO"])

# 열 순서 동기화
for c in col_order:
    if c not in df.columns:
        df[c] = ""

rogue_cols = [c for c in df.columns if c not in col_order and c not in ["doc_id", "등록일시", "NO"]]
if rogue_cols:
    col_order.extend(rogue_cols)
    settings_ref.update({"column_order": col_order})

df = df[["doc_id", "등록일시"] + col_order]

date_cols = [c for c in col_order if "일" in c or "날짜" in c]
for dc in date_cols:
    if dc in df.columns:
        df[dc] = pd.to_datetime(df[dc], errors="coerce").dt.date

# NO 세팅
df.insert(0, "NO", range(1, len(df) + 1))
display_order = ["NO"] + col_order

# 🙈 점검자 열 찾기 + 화면/내보내기용 마스킹 사본 생성 (원본 df와 DB는 그대로 유지)
inspector_col = next((c for c in col_order if "점검자" in c or "점검원" in c or "직원" in c), None)
mask_active = bool(mask_inspector_on and inspector_col and inspector_col in df.columns)
sensitive_text_cols = [c for c in col_order if any(k in c for k in ["내용", "결과", "비고"])]
df_view = df.copy()
if mask_active:
    df_view[inspector_col] = df_view[inspector_col].map(mask_names)

# 고급 설정 메뉴
with st.expander("⚙️ 고급 설정: 표 항목(열) 및 행(줄) 관리 기능", expanded=False):
    tab0, tab1, tab2, tab3 = st.tabs(["➕ 행(줄) 원하는 위치에 삽입", "➕ 항목(열) 삽입 및 추가", "📝 이름 일괄 변경", "↔️ 열 순서 영구 고정"])

    with tab0:
        st.caption("💡 선택한 기존 행의 **바로 윗 줄(위치)**에 새로운 빈 데이터 행을 강제로 끼워 넣습니다.")
        name_col_for_row = next((c for c in col_order if "명" in c or "이름" in c), col_order[0])
        row_position_options = ["맨 앞에 삽입", "맨 뒤에 추가"]

        for idx, row in df.iterrows():
            if not str(row["doc_id"]).startswith("sample"):
                no_val = row["NO"]
                name_val = row.get(name_col_for_row, "데이터")
                row_position_options.append(f"[NO. {no_val}] '{name_val}' 행 위에 삽입")

        with st.form("insert_row_form", clear_on_submit=True):
            selected_row_pos = st.selectbox("어느 위치에 행을 삽입할까요?", row_position_options)

            if st.form_submit_button("⚡ 지정 위치에 행 삽입 실행"):
                with st.spinner("지정된 위치에 빈 줄 끼워 넣는 중..."):
                    if selected_row_pos == "맨 앞에 삽입":
                        non_samples = df[~df["doc_id"].str.startswith("sample", na=False)]
                        if not non_samples.empty:
                            first_ts = parse_timestamp(non_samples.iloc[0]["등록일시"])
                            new_timestamp = (first_ts - timedelta(milliseconds=500)).strftime("%Y-%m-%d %H:%M:%S.%f")
                        else:
                            new_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
                    elif selected_row_pos == "맨 뒤에 추가":
                        new_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
                    else:
                        try:
                            target_no = int(selected_row_pos.split("]")[0].split(". ")[1])
                            target_idx = df[df["NO"] == target_no].index[0]

                            if target_idx == 0:
                                first_ts = parse_timestamp(df.iloc[0]["등록일시"])
                                new_timestamp = (first_ts - timedelta(milliseconds=500)).strftime("%Y-%m-%d %H:%M:%S.%f")
                            else:
                                t_current = parse_timestamp(df.iloc[target_idx]["등록일시"])
                                t_above = parse_timestamp(df.iloc[target_idx - 1]["등록일시"])
                                midpoint = t_above + (t_current - t_above) / 2
                                new_timestamp = midpoint.strftime("%Y-%m-%d %H:%M:%S.%f")
                        except Exception:
                            new_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")

                    new_row_payload = {c: "" for c in col_order}
                    new_row_payload["등록일시"] = new_timestamp
                    for dc in date_cols:
                        new_row_payload[dc] = str(datetime.now().date())

                    db.collection("infra_management").add(new_row_payload)
                    st.success("🎉 지정된 위치에 새로운 행이 성공적으로 삽입되었습니다!")
                    st.session_state.table_version += 1
                    st.cache_data.clear()
                    st.rerun()

    with tab1:
        with st.form("add_column_form", clear_on_submit=True):
            new_col_name = st.text_input("새 항목 이름", placeholder="예: 관로 상태")
            position_options = ["맨 뒤에 추가", "맨 앞에 삽입"] + [f"'{c}' 열 앞에 삽입" for c in col_order]
            insert_pos = st.selectbox("삽입할 위치 지정", position_options)

            if st.form_submit_button("➕ 항목 삽입/추가") and new_col_name:
                new_col_name = new_col_name.strip()
                if new_col_name in df.columns or new_col_name == "NO":
                    st.warning("이미 표에 존재하는 항목 이름입니다.")
                elif new_col_name in ["doc_id", "등록일시"]:
                    st.error("시스템 예약어는 사용할 수 없습니다.")
                else:
                    with st.spinner("항목 삽입 중..."):
                        docs = db.collection("infra_management").stream()
                        for doc in docs: doc.reference.update({new_col_name: ""})

                        if insert_pos == "맨 뒤에 추가":
                            col_order.append(new_col_name)
                        elif insert_pos == "맨 앞에 삽입":
                            col_order.insert(0, new_col_name)
                        else:
                            target_col = insert_pos.split("'")[1]
                            target_idx = col_order.index(target_col)
                            col_order.insert(target_idx, new_col_name)

                        settings_ref.update({"column_order": col_order})
                        st.session_state.table_version += 1
                        st.cache_data.clear()
                        st.rerun()

    with tab2:
        with st.form("rename_column_form", clear_on_submit=True):
            st.caption("기존 항목의 이름을 서버 전체에서 안전하게 바꿉니다.")
            old_name = st.selectbox("변경할 기존 항목 선택", col_order)
            new_name = st.text_input("새로운 항목 이름", placeholder="예: 점검결과")
            if st.form_submit_button("✏️ 이름 변경 적용") and old_name and new_name:
                new_name = new_name.strip()
                if new_name in df.columns:
                    st.warning("이미 표에 존재하는 이름입니다.")
                elif new_name in ["doc_id", "등록일시", "NO"]:
                    st.error("시스템 예약어는 사용할 수 없습니다.")
                else:
                    with st.spinner("데이터 이전 및 이름 변경 중..."):
                        docs = db.collection("infra_management").stream()
                        for doc in docs:
                            d_dict = doc.to_dict()
                            if old_name in d_dict:
                                doc.reference.update({
                                    new_name: d_dict[old_name],
                                    old_name: firestore.DELETE_FIELD
                                })
                        idx = col_order.index(old_name)
                        col_order[idx] = new_name
                        settings_ref.update({"column_order": col_order})
                        st.success(f"'{old_name}' ➔ '{new_name}' 변경 완료!")
                        st.session_state.table_version += 1
                        st.cache_data.clear()
                        st.rerun()

    with tab3:
        st.caption("💡 아래 표에서 각 항목의 **[출력 순서]** 숫자를 원하는 대로 변경(더블클릭 후 입력)한 뒤, 맨 아래 **[💾 순서 영구 조정 적용]** 버튼을 누르면 메인 표에 즉시 반영됩니다.")
        order_data = pd.DataFrame({
            "항목(열) 이름": col_order,
            "출력 순서 (숫자가 작을수록 왼쪽 배치)": [i + 1 for i in range(len(col_order))]
        })

        edited_order_df = st.data_editor(
            order_data,
            column_config={
                "항목(열) 이름": st.column_config.TextColumn("항목(열) 이름", disabled=True),
                "출력 순서 (숫자가 작을수록 왼쪽 배치)": st.column_config.NumberColumn("출력 순서", min_value=1, max_value=len(col_order), step=1)
            },
            hide_index=True,
            use_container_width=True,
            key="column_reorder_matrix"
        )

        if st.button("💾 순서 영구 조정 적용", use_container_width=True, type="primary"):
            with st.spinner("클라우드 서버에 순서 고정 중..."):
                new_order = edited_order_df.sort_values("출력 순서 (숫자가 작을수록 왼쪽 배치)")["항목(열) 이름"].tolist()
                settings_ref.set({"column_order": new_order})
                st.success("🎉 열 순서 설정이 데이터베이스에 영구 반영되었습니다!")
                st.session_state.table_version += 1
                st.cache_data.clear()
                st.rerun()

st.markdown("---")

# 🛡️ 안전한 단건 입력 팝업 폼
with st.expander("➕ [안전 입력] 새로운 현장 점검 결과 단건 등록", expanded=False):
    st.info("💡 내용이 길거나 네트워크가 불안정할 때 사용하세요. 작성 중 튕겨도 서버 통신 오류를 막아주며, [전송]을 누르는 즉시 클라우드에 안전하게 저장됩니다.")
    with st.form("safe_single_entry_form", clear_on_submit=True):
        new_data = {}
        cols = st.columns(2)

        for i, c in enumerate(col_order):
            with cols[i % 2]:
                if "상태" in c:
                    new_data[c] = st.selectbox(c, ["정상", "점검필요", "정비중", "조치완료"])
                elif "일" in c or "날짜" in c:
                    new_data[c] = st.date_input(c, datetime.now().date())
                elif "내용" in c or "결과" in c or "비고" in c:
                    new_data[c] = st.text_area(c, placeholder=f"{c} 입력")
                elif "사진" in c or "URL" in c or "링크" in c:
                    st.caption(f"※ '{c}' 항목은 전송 완료 후 하단의 '사진 등록' 메뉴를 통해 업로드하세요.")
                    new_data[c] = ""
                else:
                    new_data[c] = st.text_input(c, placeholder=f"{c} 입력")

        if st.form_submit_button("🚀 클라우드로 즉시 전송하기", type="primary", use_container_width=True):
            with st.spinner("안전하게 데이터 전송 중..."):
                for k, v in new_data.items():
                    if isinstance(v, type(datetime.now().date())):
                        new_data[k] = str(v)

                new_data["등록일시"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
                db.collection("infra_management").add(new_data)

                st.session_state.table_version += 1
                st.cache_data.clear()
                st.success("🎉 데이터가 증발 없이 안전하게 서버에 전송되었습니다!")
                st.rerun()

st.markdown("---")

col_title, col_save = st.columns([7, 3])
with col_title:
    st.subheader("📊 하수관로 시설물 점검이력대장 (엑셀 형태)")
    if mask_active:
        st.caption("🙈 점검자 이름 가리기가 켜져 있습니다 (표·CSV·엑셀 모두 가려진 상태로 표시/저장됩니다).")
    st.caption("💡 **Tip:** 표 우측 상단의 확대(⛶)로 넓게 작업하신 후, **축소(ESC)해서 우측 [일괄 저장]**을 누르세요. 창을 줄여도 작성한 내용은 유지됩니다!")
with col_save:
    st.markdown("<div style='margin-top: 15px;'></div>", unsafe_allow_html=True)
    save_btn = st.button("💾 표 변경사항 일괄 저장", use_container_width=True, type="primary")

for c in col_order:
    if any(keyword in c for keyword in ["사진", "URL", "링크", "위치", "지도"]):
        df[c] = df[c].map(lambda x: None if pd.isna(x) or str(x).strip() == "" else x)

dynamic_config = {
    "doc_id": None,
    "등록일시": None,
    "NO": st.column_config.NumberColumn("NO", disabled=True)
}

for c in col_order:
    if mask_active and c == inspector_col:
        # 마스킹된 값이 DB에 덮어써지지 않도록 읽기 전용 처리
        dynamic_config[c] = st.column_config.TextColumn(c, disabled=True, help="🙈 이름 가리기 켜짐 — 수정하려면 사이드바에서 끄세요")
    elif "상태" in c:
        dynamic_config[c] = st.column_config.SelectboxColumn(c, options=["정상", "점검필요", "정비중", "조치완료"])
    elif any(keyword in c for keyword in ["사진", "URL", "링크"]):
        dynamic_config[c] = st.column_config.ImageColumn(c, help="📸 현장 점검 사진 미리보기")
    elif "위치" in c or "지도" in c:
        dynamic_config[c] = st.column_config.LinkColumn(c, display_text="📍 지도 보기")
    elif "일" in c or "날짜" in c:
        dynamic_config[c] = st.column_config.DateColumn(c, default=datetime.now().date())
    elif "내용" in c:
        dynamic_config[c] = st.column_config.TextColumn(c, width="medium")
    elif any(keyword in c for keyword in ["비고", "결과"]):
        dynamic_config[c] = st.column_config.TextColumn(c, width="large")

editor_key = f"infra_table_editor_{st.session_state.table_version}_{int(mask_active)}"

edited_df = st.data_editor(
    df_view,
    column_order=display_order,
    column_config=dynamic_config,
    num_rows="dynamic",
    use_container_width=True,
    hide_index=True,
    key=editor_key
)

st.markdown(" ")
export_df = edited_df[display_order].copy()
for _c in sensitive_text_cols:
    if _c in export_df.columns:
        export_df[_c] = export_df[_c].map(mask_sensitive_text)  # 🙈 전화번호·주민번호·이메일 자동 마스킹

col_down1, col_down2 = st.columns(2)

with col_down1:
    csv_data = export_df.to_csv(index=False).encode('utf-8-sig')
    st.download_button(
        label="📥 기본 표 다운로드 (빠름, 텍스트 전용)",
        data=csv_data,
        file_name=f"하수관로_시설물_점검이력대장_{datetime.now().strftime('%Y%m%d')}.csv",
        mime="text/csv",
        use_container_width=True,
        type="secondary",
        on_click=log_access,
        args=("CSV 다운로드", f"이름가리기={mask_active}"),
    )

with col_down2:
    st.caption("⚡ 처음 한 번은 사진 축소본(썸네일)을 만드느라 시간이 걸리고, 그 뒤로는 저장된 축소본을 재사용해 훨씬 빠릅니다.")
    st.caption(
        f"📌 사진이 많으면 번호(NO) 구간을 나눠 저장하세요. 한 파일에 사진을 최대 {EXCEL_TOTAL_PHOTO_CAP}장 담고, 넘으면 이어서 받을 번호를 알려드립니다. "
        "⚠️ 구간을 모두 받기 전에는 행을 삭제하지 마세요 (삭제하면 번호가 앞으로 당겨집니다)."
    )
    xl_start = st.number_input("시작 번호 (NO)", min_value=1, step=1, key="xl_range_start")
    xl_end = st.number_input("끝 번호 (NO) · 0이면 마지막까지", min_value=0, step=1, key="xl_range_end")
    if st.button("🖼️ 사진 포함 정식 엑셀 생성하기", use_container_width=True):
        xl_start, xl_end = int(xl_start), int(xl_end)
        rows_src, range_error = edited_df, ""
        if xl_end and xl_end < xl_start:
            range_error = "끝 번호가 시작 번호보다 작습니다. 번호를 다시 확인해 주세요."
        elif xl_start > 1 or xl_end > 0:
            no_num = pd.to_numeric(edited_df["NO"], errors="coerce")
            sel = no_num >= xl_start
            if xl_end > 0:
                sel = sel & (no_num <= xl_end)
            rows_src = edited_df[sel]
            if rows_src.empty:
                range_error = "선택한 번호 범위에 해당하는 행이 없습니다. 번호를 다시 확인해 주세요."

        if range_error:
            st.warning(f"⚠️ {range_error}")
        else:
            photo_col_name = next((c for c in col_order if "사진" in c or "URL" in c or "링크" in c), None)
            progress_bar = st.progress(0.0, text="사진 목록을 불러오는 중...")

            # 🔧 표에는 대표사진 1장만 남아있으므로, DB에서 각 행의 '전체 사진 목록'을 doc_id 기준으로 다시 불러온다
            full_photos_by_id = {}
            for doc in db.collection("infra_management").stream():
                d = doc.to_dict()
                raw_val = d.get(photo_col_name, []) if photo_col_name else []
                if isinstance(raw_val, list):
                    urls = [str(u).strip() for u in raw_val if str(u).strip().startswith("http")]
                elif isinstance(raw_val, str) and raw_val.strip().startswith("http"):
                    urls = [raw_val.strip()]
                else:
                    urls = []
                full_photos_by_id[doc.id] = urls

            def _on_excel_progress(phase, done, total):
                if phase == "photos":
                    progress_bar.progress(min(done / max(total, 1), 1.0) * 0.9, text=f"사진 준비 중... {done}/{total}장")
                else:
                    progress_bar.progress(0.95, text="엑셀 파일 만드는 중...")

            try:
                xlsx_bytes, xl_stats = build_excel_with_photos(
                    rows_src, display_order, photo_col_name, full_photos_by_id, sensitive_text_cols, _on_excel_progress
                )
            except Exception as e:
                xlsx_bytes, xl_stats = None, None
                progress_bar.empty()
                st.error(f"엑셀 생성 중 오류가 발생했습니다: {type(e).__name__}: {e}")

            if xlsx_bytes is not None:
                progress_bar.empty()
                _f_no, _l_no = xl_stats["first_no"], xl_stats["last_no"]
                _has_range = _f_no is not None and _l_no is not None
                st.session_state.excel_output = xlsx_bytes
                st.session_state.excel_partial = int(xl_stats["deferred"])  # 0이면 완성본, 1 이상이면 사진이 덜 들어간 임시본
                st.session_state.excel_next_no = xl_stats["next_no"]       # 한도에 닿아 끊겼다면 이어서 받을 시작 번호
                st.session_state.excel_label = f"NO{_f_no}-{_l_no}" if _has_range else ""
                log_access("엑셀 생성", f"이름가리기={mask_active}, 번호={_f_no}~{_l_no}, 사진={xl_stats['placed']}장")
                _range_text = f"NO {_f_no}~{_l_no} · " if _has_range else ""
                if xl_stats["deferred"]:
                    st.warning(
                        f"⏳ 시간 제한({SLOW_PATH_BUDGET_SEC}초) 때문에 사진 {xl_stats['deferred']}장이 아직 준비되지 않았습니다. "
                        "같은 버튼을 한 번 더 누르면 이어서 처리해 완성합니다 (이미 만든 썸네일은 저장되어 있어 훨씬 빠릅니다)."
                    )
                else:
                    st.success(
                        f"✅ 엑셀 파일 생성이 완료되었습니다! ({_range_text}{xl_stats['rows']}행 · 사진 {xl_stats['placed']}장 · "
                        f"{len(xlsx_bytes) / 1024 / 1024:.1f}MB · {xl_stats['elapsed']:.0f}초) 아래 버튼을 눌러 저장하세요."
                    )
                if xl_stats["rows_cut"]:
                    st.info(
                        f"ℹ️ 한 파일에 담는 사진 한도({EXCEL_TOTAL_PHOTO_CAP}장) 때문에 NO {_l_no}까지만 담았습니다. "
                        f"남은 {xl_stats['rows_cut']}행은 시작 번호를 {xl_stats['next_no']}로 해서 이어서 만드세요."
                    )
                if xl_stats["extra"]:
                    st.info(
                        f"ℹ️ 한 행에 {EXCEL_MAX_PHOTOS_PER_ROW}장을 넘는 사진 {xl_stats['extra']}장은 같은 파일의 "
                        f"'{EXCEL_EXTRA_SHEET_NAME}' 시트에 담았습니다 (NO로 어느 행 사진인지 찾을 수 있습니다)."
                    )
                if xl_stats["saved"]:
                    st.caption(f"🆕 이번에 새로 만든 썸네일 {xl_stats['saved']}장을 저장해 두었습니다. 다음부터는 훨씬 빨라집니다.")
                if xl_stats["made"] > xl_stats["saved"]:
                    st.caption(f"⚠️ 새로 만든 썸네일 {xl_stats['made'] - xl_stats['saved']}장은 저장하지 못했습니다 (이번 엑셀에는 정상 포함됨). 다음에 다시 시도합니다.")
                if xl_stats["failed"]:
                    st.warning(
                        f"⚠️ 사진 {xl_stats['failed']}장은 불러오지 못해 '사진 로드 실패'로 표시했습니다 "
                        f"(삭제된 사진이거나 네트워크 오류일 수 있습니다). 첫 오류: {xl_stats['first_error']}"
                    )
                if xl_stats["capped"]:
                    st.warning(f"⚠️ 한 행에 사진이 {EXCEL_TOTAL_PHOTO_CAP}장을 넘어 {xl_stats['capped']}장은 이 엑셀에 담지 못했습니다.")

    if "excel_output" in st.session_state:
        if st.session_state.get("excel_partial"):
            st.caption(f"⚠️ 아래 파일은 사진 {st.session_state.excel_partial}장이 빠진 임시본입니다. 위 버튼을 한 번 더 눌러 완성하세요.")
        _xl_label = st.session_state.get("excel_label", "")
        st.download_button(
            label="💾 완성된 엑셀(.xlsx) 저장하기",
            data=st.session_state.excel_output,
            file_name=f"하수관로_시설물_점검이력대장_사진포함_{_xl_label + '_' if _xl_label else ''}{datetime.now().strftime('%Y%m%d')}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
            type="primary",
            on_click=log_access,
            args=("엑셀 다운로드", f"이름가리기={mask_active}"),
        )
        _xl_next = st.session_state.get("excel_next_no")
        if _xl_next and not st.session_state.get("excel_partial"):  # 사진이 덜 들어간 임시본이면 먼저 완성하도록 다음 구간 버튼은 숨김
            if st.session_state.get("xl_range_start") != _xl_next:
                st.button(f"▶ 다음 구간 이어받기 (시작 번호를 {_xl_next}로 채우기)", on_click=_fill_next_excel_start, use_container_width=True)
            else:
                st.caption(f"👉 시작 번호가 {_xl_next}로 채워졌습니다. 위의 '사진 포함 정식 엑셀 생성하기'를 누르면 다음 파일이 만들어집니다.")

# 4. 수동 일괄 저장 로직
photo_col = next((c for c in col_order if "사진" in c or "URL" in c or "링크" in c), None)

if save_btn:
    editor_state = st.session_state.get(editor_key, {})
    has_changes = False

    if editor_state.get("edited_rows"):
        for row_idx, changes in editor_state["edited_rows"].items():
            doc_id = df.iloc[int(row_idx)]["doc_id"]
            if "NO" in changes: del changes["NO"]

            if photo_col and photo_col in changes and (changes[photo_col] is None or str(changes[photo_col]).strip() == ""):
                changes[photo_col] = []

            if mask_active and inspector_col in changes:
                del changes[inspector_col]  # 🙈 마스킹된 이름이 원본을 덮어쓰지 않게 차단

            for k, v in list(changes.items()):
                if isinstance(v, type(datetime.now().date())):
                    changes[k] = str(v)

                if ("위치" in k or "지도" in k) and v:
                    val_str = str(v).strip()
                    if not (val_str.startswith("http://") or val_str.startswith("https://")):
                        coord_match = re.match(r"^\s*(-?\d{1,3}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)\s*$", val_str)
                        if coord_match:
                            changes[k] = build_kakao_link(float(coord_match.group(1)), float(coord_match.group(2)))
                        else:
                            changes[k] = f"https://map.kakao.com/link/search/{quote(val_str)}"

            if str(doc_id).startswith("sample"):
                row_full = df.iloc[int(row_idx)].to_dict()
                row_full.update(changes)
                if "doc_id" in row_full: del row_full["doc_id"]
                if "NO" in row_full: del row_full["NO"]
                row_full["등록일시"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
                for dc in date_cols:
                    if dc in row_full: row_full[dc] = str(row_full.get(dc, datetime.now().date()))
                row_full = {k: ("" if pd.isna(v) else v) for k, v in row_full.items()}
                db.collection("infra_management").add(row_full)
            else:
                db.collection("infra_management").document(str(doc_id)).update(changes)
        has_changes = True

    if editor_state.get("added_rows"):
        for row in editor_state["added_rows"]:
            row_data = row.copy()
            if "NO" in row_data: del row_data["NO"]

            row_data["등록일시"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
            for dc in date_cols:
                if dc in row_data: row_data[dc] = str(row_data.get(dc, datetime.now().date()))

            for k, v in list(row_data.items()):
                if ("위치" in k or "지도" in k) and v:
                    val_str = str(v).strip()
                    if not (val_str.startswith("http://") or val_str.startswith("https://")):
                        coord_match = re.match(r"^\s*(-?\d{1,3}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)\s*$", val_str)
                        if coord_match:
                            row_data[k] = build_kakao_link(float(coord_match.group(1)), float(coord_match.group(2)))
                        else:
                            row_data[k] = f"https://map.kakao.com/link/search/{quote(val_str)}"

            row_data = {k: ("" if pd.isna(v) else v) for k, v in row_data.items()}
            db.collection("infra_management").add(row_data)
        has_changes = True

    if editor_state.get("deleted_rows"):
        for row_idx in editor_state["deleted_rows"]:
            doc_id = df.iloc[int(row_idx)]["doc_id"]
            if not str(doc_id).startswith("sample"):
                try:
                    doc_ref = db.collection("infra_management").document(str(doc_id))
                    doc_snap = doc_ref.get()
                    if doc_snap.exists:
                        doc_data = doc_snap.to_dict()
                        if photo_col:
                            photo_url = doc_data.get(photo_col, "")
                            if isinstance(photo_url, list):
                                for url in photo_url:
                                    if "sisul-2026.firebasestorage.app/" in url:
                                        blob_name = url.split("sisul-2026.firebasestorage.app/")[-1]
                                        delete_photo_with_thumb(blob_name)  # 원본 + 엑셀용 썸네일 함께 삭제
                            elif photo_url and "sisul-2026.firebasestorage.app/" in photo_url:
                                blob_name = photo_url.split("sisul-2026.firebasestorage.app/")[-1]
                                delete_photo_with_thumb(blob_name)  # 원본 + 엑셀용 썸네일 함께 삭제
                    doc_ref.delete()
                except Exception:
                    pass
        has_changes = True

    if has_changes:
        st.cache_data.clear()
        st.success("🎉 작성하신 모든 내용이 클라우드에 안전하게 일괄 저장되었습니다!")
        st.rerun()
    else:
        st.info("새로 변경되거나 추가된 내용이 없습니다.")

st.markdown("---")

# 5. 모바일 현장 사진 업로드 (💡 에러 및 잔상 완벽 해결 버전)
st.subheader("📸 모바일 현장 점검 사진 등록")

# 🔧 직전 업로드의 GPS 자동인식 결과를 rerun 이후에도 보여줌
if "gps_upload_result" in st.session_state:
    result = st.session_state.pop("gps_upload_result")
    count = result["count"]
    status = result["status"]
    reasons = result["reasons"]

    if status == "applied":
        st.success(f"🎉 {count}장의 사진이 추가되었고, 사진 속 GPS 좌표로 위치도 자동 등록되었습니다!")
    elif status == "already_filled":
        st.success(f"🎉 {count}장의 사진이 추가되었습니다. (위치 칸에 이미 값이 있어 GPS로 덮어쓰지 않았습니다)")
    elif status == "no_gps":
        st.success(f"🎉 {count}장의 사진이 추가되었습니다.")
        with st.expander("ℹ️ 위치 칸이 자동으로 안 채워진 이유", expanded=True):
            for i, reason in enumerate(reasons):
                st.write(f"- 사진 {i+1}: {reason}")
    else:
        st.success(f"🎉 성공적으로 {count}장의 사진이 대장에 추가 통합되었습니다!")

if photo_col:
    date_col = next((c for c in col_order if "일" in c or "날짜" in c), None)

    name_candidates = [c for c in col_order if "명" in c or "이름" in c]
    if name_candidates:
        name_col = name_candidates[0]
    else:
        other_cols = [c for c in col_order if c != date_col]
        name_col = other_cols[0] if other_cols else col_order[0]

    facility_options = {}

    for idx, row in edited_df.iloc[::-1].iterrows():
        if pd.isna(row['doc_id']) or str(row['doc_id']) == "nan":
            continue

        no_val = row.get("NO", "?")
        name_val = row.get(name_col, "이름없음")
        date_val = row.get(date_col, "날짜미상") if date_col else ""

        label = f"[NO. {no_val}] {name_val} (점검일: {date_val})"
        facility_options[label] = str(row['doc_id'])

    if facility_options:
        selected_label = st.selectbox("사진을 매핑할 시설물을 선택하세요:", list(facility_options.keys()))
        target_doc_id = facility_options[selected_label]

        target_doc_ref = db.collection("infra_management").document(target_doc_id)
        doc_snap = target_doc_ref.get()

        # 💡 방어 로직: DB에 비정상적인 빈칸 데이터가 섞여 있어도 걸러내어 안전하게 사진만 표시합니다.
        existing_photos = []
        if doc_snap.exists:
            raw_data = doc_snap.to_dict().get(photo_col, [])
            if isinstance(raw_data, list):
                existing_photos = [str(url).strip() for url in raw_data if str(url).strip().startswith("http")]
            elif isinstance(raw_data, str) and raw_data.strip().startswith("http"):
                existing_photos = [raw_data.strip()]

        # 기존 사진 출력 및 삭제 구역
        if existing_photos:
            st.write(f"📊 현재 이 항목에 등록된 누적 사진: 총 {len(existing_photos)}장 (첫 번째 사진이 표에 대표로 표시됩니다)")
            img_cols = st.columns(min(len(existing_photos), 5))
            for i, img_url in enumerate(existing_photos):
                with img_cols[i % 5]:
                    st.image(img_url, caption=f"사진 #{i+1}", use_container_width=True)

            if st.button("🗑️ 이 항목의 기존 사진 모두 삭제(초기화)", type="secondary"):
                with st.spinner("사진 링크 제거 중..."):
                    target_doc_ref.update({photo_col: []})
                    st.success("기존 사진 데이터가 완전히 초기화되었습니다.")
                    st.cache_data.clear()
                    st.rerun()

        st.markdown(" ")

        # 💡 해결 방법: Streamlit 폼(Form)을 사용해 '사진 업로드'와 '찌꺼기 자동 초기화'를 가장 안전하게 수행합니다.
        with st.form(key=f"upload_form_{target_doc_id}", clear_on_submit=True):
            uploaded_files = st.file_uploader(
                "스마트폰 카메라로 촬영하거나 갤러리에서 사진들을 선택하세요. (여러 장 동시 선택 가능)",
                type=["jpg", "jpeg", "png"],
                accept_multiple_files=True
            )
            overwrite_gps = st.checkbox("📍 위치 칸에 이미 값이 있어도 새 사진의 GPS 좌표로 덮어쓰기", value=False)
            privacy_ok = st.checkbox("🔒 사진에 사람 얼굴·차량번호판·명찰·서류 등 개인정보가 찍히지 않았음을 확인했습니다", value=False)
            submit_upload = st.form_submit_button("🚀 선택한 모든 사진 추가 등록", type="primary", use_container_width=True)

            if submit_upload:
                if uploaded_files and not privacy_ok:
                    st.warning("개인정보(얼굴·차량번호판 등) 미포함 확인란에 체크해야 등록할 수 있습니다.")
                elif uploaded_files:
                    with st.spinner("모든 이미지 서버 전송 중..."):
                        try:
                            new_urls = []
                            detected_latlng = None  # 🔧 여러 장 중 GPS 있는 첫 사진 좌표를 저장
                            gps_reasons = []  # 🔧 진단용: 각 사진의 GPS 추출 결과 사유

                            for idx, uploaded_file in enumerate(uploaded_files):
                                file_bytes = uploaded_file.read()  # 🔧 바이트를 한 번만 읽어서 재사용

                                gps_result, gps_reason = extract_gps_from_image(file_bytes)
                                gps_reasons.append(gps_reason)
                                if detected_latlng is None and gps_result:
                                    detected_latlng = gps_result

                                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                                file_name = f"infra_photos/{target_doc_id}_{timestamp}_{idx}.jpg"

                                blob = bucket.blob(file_name)
                                blob.upload_from_string(strip_exif_to_jpeg(file_bytes), content_type="image/jpeg")
                                blob.make_public()
                                new_urls.append(blob.public_url)

                            if target_doc_id.startswith("sample"):
                                st.warning("먼저 표에 내용을 입력하시고 [일괄 저장]을 누르신 후에 사진을 올려주세요.")
                            else:
                                updated_photos = existing_photos + new_urls
                                update_payload = {photo_col: updated_photos}

                                # 🔧 GPS 좌표를 찾았고, 위치 칸이 비어있거나 덮어쓰기를 선택했으면 자동으로 채움
                                location_col = next((c for c in col_order if "위치" in c or "지도" in c), None)
                                location_status = "no_gps"  # no_gps / already_filled / applied / no_column
                                if not location_col:
                                    location_status = "no_column"
                                elif detected_latlng:
                                    current_loc = doc_snap.to_dict().get(location_col, "") if doc_snap.exists else ""
                                    if str(current_loc).strip() and not overwrite_gps:
                                        location_status = "already_filled"
                                    else:
                                        lat, lng = detected_latlng
                                        update_payload[location_col] = build_kakao_link(lat, lng)
                                        location_status = "applied"

                                target_doc_ref.update(update_payload)

                                # 🔧 rerun 직전 메시지가 바로 사라지는 문제 방지: session_state에 저장해뒀다가 재실행 후 표시
                                st.session_state["gps_upload_result"] = {
                                    "count": len(new_urls),
                                    "status": location_status,
                                    "reasons": gps_reasons,
                                }
                                st.cache_data.clear()
                                st.rerun()
                        except Exception as e:
                            st.error(f"사진 매핑 실패: {e}")
                else:
                    st.warning("선택된 사진 파일이 없습니다. 먼저 사진을 골라주세요.")
    else:
        st.info("등록 가능한 시설물이 없습니다. 위의 표에 데이터를 먼저 입력해주세요.")
else:
    st.warning("이름에 '사진', 'URL', '링크' 중 하나가 포함된 항목(열)이 있어야 사진을 매핑할 수 있습니다.")

st.markdown("---")
st.subheader("🗺️ 시설물 위치 지도 확인")

location_col_for_map = next((c for c in col_order if "위치" in c or "지도" in c), None)

if location_col_for_map and photo_col and 'facility_options' in dir() and facility_options:
    map_facility_label = st.selectbox(
        "지도를 확인할 시설물을 선택하세요:",
        list(facility_options.keys()),
        key="map_facility_select"
    )
    map_doc_id = facility_options[map_facility_label]
    map_doc_ref = db.collection("infra_management").document(map_doc_id)
    map_doc_snap = map_doc_ref.get()

    if map_doc_snap.exists:
        saved_url = map_doc_snap.to_dict().get(location_col_for_map, "")
        latlng = extract_latlng_from_maps_url(saved_url)

        if latlng:
            lat, lng = latlng
            st.caption(f"📍 좌표: {lat:.6f}, {lng:.6f}")
            st.link_button("🗺️ 카카오맵에서 이 위치 보기 (새 탭)", build_kakao_link(lat, lng), use_container_width=True)
        elif saved_url:
            st.caption("📍 이름/주소로 등록된 위치입니다 (정확한 좌표 없음)")
            st.link_button("🗺️ 카카오맵에서 검색 결과 보기 (새 탭)", saved_url, use_container_width=True)
        else:
            st.info("이 시설물은 아직 좌표(위치)가 등록되지 않았습니다.")

        st.markdown(" ")
        with st.expander("✏️ 좌표 직접 입력 / 수정 (카카오맵·네이버지도에서 복사해오기)", expanded=(latlng is None)):
            st.caption(
                "💡 카카오맵 앱이나 네이버지도 앱에서 해당 위치를 길게 눌러 '좌표 복사'를 누르면 "
                "\"위도, 경도\" 형식의 텍스트가 복사됩니다. 그걸 그대로 아래에 붙여넣으세요."
            )
            st.link_button("🗺️ 카카오맵에서 위치 검색하기 (새 탭)", "https://map.kakao.com/")

            pasted_coord = st.text_input(
                "좌표 붙여넣기 (예: 35.857350, 128.601470)",
                key=f"paste_coord_{map_doc_id}"
            )
            if st.button("💾 이 좌표로 저장", key=f"save_coord_{map_doc_id}"):
                parsed = extract_latlng_from_maps_url(pasted_coord)
                if parsed:
                    p_lat, p_lng = parsed
                    map_doc_ref.update({
                        location_col_for_map: build_kakao_link(p_lat, p_lng)
                    })
                    st.success("🎉 좌표가 저장되었습니다!")
                    st.cache_data.clear()
                    st.rerun()
                else:
                    st.error("좌표 형식을 인식하지 못했습니다. \"위도, 경도\" 형식인지 확인해주세요.")
elif location_col_for_map:
    st.info("등록된 시설물이 없습니다. 위의 표에 데이터를 먼저 입력해주세요.")
else:
    st.warning("이름에 '위치' 또는 '지도'가 포함된 항목(열)이 있어야 지도를 표시할 수 있습니다.")

# ==========================================================
# 🚨 [신규] 반복 문제 및 예방 안전활동 분석 (규칙 기반 자동 분석 — 별도 AI 호출 없음)
# ==========================================================
st.markdown("---")
with st.expander("🚨 반복 문제 및 예방 안전활동 분석 (자동)", expanded=True):
    st.markdown(
        "<p style='font-size:16px; font-weight:700; color:#111;'>"
        "이 화면을 열 때마다 현재 등록된 전체 점검 기록을 기준으로 매번 새로 계산됩니다. "
        "<b>점검결과·비고 칸에 실제로 적힌 내용</b>을 대상으로 문제 키워드를 찾습니다 "
        "(점검내용 칸은 점검하게 된 사유일 뿐이라 제외하고, 점검결과가 비어있거나 점검내용과 똑같이 반복된 경우도 "
        "'특이사항 없음'으로 보고 제외합니다).</p>",
        unsafe_allow_html=True,
    )

    content_col = next((c for c in col_order if "내용" in c), None)
    result_col = next((c for c in col_order if "결과" in c), None)
    name_col_analysis = next((c for c in col_order if "명" in c or "이름" in c), None)
    biz_col = next((c for c in col_order if "사업처" in c), None)
    area_col = next((c for c in col_order if "지역" in c or "하천" in c), None)
    status_col = next((c for c in col_order if "상태" in c), None)
    bigo_col = next((c for c in col_order if "비고" in c), None)

    analysis_df = edited_df.copy()
    content_text = analysis_df[content_col].fillna("").astype(str).str.strip() if content_col and content_col in analysis_df.columns else pd.Series([""] * len(analysis_df), index=analysis_df.index)
    result_text = analysis_df[result_col].fillna("").astype(str).str.strip() if result_col and result_col in analysis_df.columns else pd.Series([""] * len(analysis_df), index=analysis_df.index)
    bigo_text = analysis_df[bigo_col].fillna("").astype(str).str.strip() if bigo_col and bigo_col in analysis_df.columns else pd.Series([""] * len(analysis_df), index=analysis_df.index)

    # 🔧 점검결과가 비어있거나, 점검내용을 그대로 복사/반복한 경우는 '실제 발견 사항 없음'으로 간주
    #    + 비고 칸(현재/과거 문제 장소 기록)도 함께 문제 판단 대상에 포함
    valid_result_only = result_text.where((result_text != "") & (result_text != content_text), "")
    analysis_df["__유효결과"] = (valid_result_only + " " + bigo_text).str.strip()

    # 🔧 비슷한 표현을 하나로 묶고, ①번 표에는 "스크린 막힘/이물질"처럼 구체적인 이름으로 보여주기 위한 그룹 정의
    # 🔧 스크린 막힘 판정: '스크린' 단독 언급은 제외하고, 막힘/이물질 계열 표현이 있으면 해당
    BLOCK_TERMS = ["막힘", "막힌", "막혀", "막혔", "막음", "막았", "폐쇄", "이물질", "이물", "쓰레기",
                   "낙엽", "협잡물", "부유물", "퇴적", "걸림", "걸려", "끼임", "끼어", "적체"]
    PROBLEM_KEYWORD_GROUPS = [
        ("스크린 막힘/이물질", ["스크린"] + BLOCK_TERMS),  # 막힘/이물질 계열 표현이 있으면 스크린 언급 여부와 관계없이 포함
        ("토사·오수 유입", ["토사", "유입"]),
        ("악취 발생", ["악취"]),
        ("민원 발생", ["민원"]),
        ("고장·손상·부식·중성화", ["고장", "손상", "부식", "중성화"]),
        ("누수", ["누수"]),
        ("맨홀 이탈", ["이탈"]),
        ("개선·기능저하", ["개선", "저하"]),
        ("동절기 피해(결빙/동파)", ["결빙", "동파"]),
        ("침수", ["침수"]),
    ]
    # is_real_problem() 등 개별 키워드 매칭에 쓰는 평면 목록 (기존 로직과 호환)
    # '스크린' 단독 언급(예: "스크린 열림")은 문제로 보지 않으므로 평면 목록에서 제외
    PROBLEM_KEYWORDS = [term for _, terms in PROBLEM_KEYWORD_GROUPS for term in terms if term != "스크린"]

    def group_match(label, text):
        """키워드 그룹별 해당 여부 (스크린 막힘/이물질 그룹은 막힘·이물질 계열 표현만 있으면 해당)"""
        terms = dict(PROBLEM_KEYWORD_GROUPS)[label]
        if label == "스크린 막힘/이물질":
            return any(b in text for b in BLOCK_TERMS)
        return any(term in text for term in terms)
    # 🔧 "이탈 확인 - 이상 없음"처럼 문제 단어가 있어도 결론이 부정형이면 진짜 문제가 아니므로 제외
    NEGATION_TERMS = [
        "이상없음", "이상 없음", "이상무", "이상 무", "문제없음", "문제 없음",
        "특이사항 없음", "특이사항없음", "양호", "정상",
        "이물질 없음", "이물질없음", "막힘 없음", "막힘없음", "쓰레기 없음", "쓰레기없음"
    ]

    def is_real_problem(text):
        if not text:
            return False
        if not any(kw in text for kw in PROBLEM_KEYWORDS):
            return False
        if any(neg in text for neg in NEGATION_TERMS):
            return False
        # "오수 유입 X", "스크린 X"처럼 이 데이터에서 'X'는 '아님/없음'을 뜻하는 관용 표기
        if re.search(r"(?<![A-Za-z])X(?![A-Za-z])", text):
            return False
        return True

    # 🔧 [신규] "문제 장소"/"과거 문제 장소"는 그 자체가 하나의 태그(분류)이지 키워드가 아니므로,
    #    ①번 키워드 빈도에 넣지 않고 별도로 개수를 세고, 실제 내용은 점검결과 텍스트로 판단
    is_problem_place_tag = bigo_text.str.contains("문제 장소", na=False, regex=False)
    is_past_problem_place = is_problem_place_tag & bigo_text.str.contains("과거", na=False, regex=False)
    is_current_problem_place = is_problem_place_tag & ~is_past_problem_place

    text_based_problem = analysis_df["__유효결과"].apply(is_real_problem)
    analysis_df["__문제여부"] = text_based_problem | is_problem_place_tag
    problem_rows_all = analysis_df[analysis_df["__문제여부"]]

    # 🔧 "좌안1번"처럼 하천마다 겹칠 수 있는 시설명을 구분하기 위해, 지역(하천,지역)·사업처를 붙인 표시용 라벨 생성
    def build_facility_label(row):
        name = str(row.get(name_col_analysis, "")).strip() if name_col_analysis else ""
        area = str(row.get(area_col, "")).strip() if area_col and area_col in analysis_df.columns else ""
        biz = str(row.get(biz_col, "")).strip() if biz_col and biz_col in analysis_df.columns else ""
        prefix = area if area and area.lower() != "nan" else (biz if biz and biz.lower() != "nan" else "")
        if prefix and name:
            return f"{prefix} · {name}"
        return name

    if name_col_analysis and name_col_analysis in analysis_df.columns:
        analysis_df["__시설라벨"] = analysis_df.apply(build_facility_label, axis=1)
        problem_rows_all = analysis_df[analysis_df["__문제여부"]]

    # ==========================================================
    # ⓪ [신규] 상태별 현황 — 정상/점검필요/정비중/조치완료 건수 + 주의가 필요한 행 번호(NO) 나열
    # ==========================================================
    st.markdown("#### ⓪ 상태별 현황", unsafe_allow_html=True)
    if status_col and status_col in analysis_df.columns:
        status_series = analysis_df[status_col].fillna("").astype(str).str.strip().replace("", "미기재")
        status_counts = status_series.value_counts()
        status_color_map = {"정상": "#2e7d32", "조치완료": "#2e7d32", "점검필요": "#c0392b", "정비중": "#e08e0b", "미기재": "#888888"}

        cards_html = "<div style='display:flex; flex-wrap:wrap; gap:12px; margin-bottom:16px;'>"
        for status_name, cnt in status_counts.items():
            color = status_color_map.get(status_name, "#555555")
            cards_html += (
                f"<div style='flex:1; min-width:130px; border:2px solid {color}; border-radius:10px; padding:14px; text-align:center; background:#fff;'>"
                f"<div style='font-size:15px; font-weight:700; color:{color};'>{status_name}</div>"
                f"<div style='font-size:28px; font-weight:900; color:#111;'>{int(cnt)}건</div>"
                "</div>"
            )
        cards_html += "</div>"
        st.markdown(cards_html, unsafe_allow_html=True)

        no_col_name = "NO" if "NO" in analysis_df.columns else None
        for att_status in ["점검필요", "정비중"]:
            att_rows = analysis_df[status_series == att_status]
            if len(att_rows) > 0:
                if no_col_name:
                    no_list = ", ".join(str(int(n)) for n in att_rows[no_col_name].tolist())
                    line = f"<b>{att_status}</b> ({len(att_rows)}건) — NO {no_list}"
                else:
                    line = f"<b>{att_status}</b> ({len(att_rows)}건)"
                color = status_color_map.get(att_status, "#555555")
                st.markdown(
                    f"<p style='font-size:15px; color:#111; background:#fff8f6; border-left:4px solid {color}; padding:8px 12px; margin:6px 0;'>{line}</p>",
                    unsafe_allow_html=True,
                )
    else:
        st.markdown("<p style='font-size:16px;color:#111;'>상태 항목을 찾을 수 없습니다.</p>", unsafe_allow_html=True)

    # ==========================================================
    # ⓪-1 [신규] 비고 '문제 장소' 태그 현황 — 개수 + 어떤 내용인지(점검결과 기반)
    # ==========================================================
    st.markdown("#### ⓪-1 비고 '문제 장소' 태그 현황", unsafe_allow_html=True)
    tag_cnt_current = int(is_current_problem_place.sum())
    tag_cnt_past = int(is_past_problem_place.sum())
    if tag_cnt_current > 0 or tag_cnt_past > 0:
        tag_cards_html = "<div style='display:flex; flex-wrap:wrap; gap:12px; margin-bottom:12px;'>"
        tag_cards_html += (
            f"<div style='flex:1; min-width:150px; border:2px solid #c0392b; border-radius:10px; padding:14px; text-align:center; background:#fff;'>"
            f"<div style='font-size:15px; font-weight:700; color:#c0392b;'>문제 장소</div>"
            f"<div style='font-size:28px; font-weight:900; color:#111;'>{tag_cnt_current}건</div></div>"
        )
        tag_cards_html += (
            f"<div style='flex:1; min-width:150px; border:2px solid #8e44ad; border-radius:10px; padding:14px; text-align:center; background:#fff;'>"
            f"<div style='font-size:15px; font-weight:700; color:#8e44ad;'>과거 문제 장소</div>"
            f"<div style='font-size:28px; font-weight:900; color:#111;'>{tag_cnt_past}건</div></div>"
        )
        tag_cards_html += "</div>"
        st.markdown(tag_cards_html, unsafe_allow_html=True)

        # 태그가 붙은 행들의 실제 점검결과 내용을 나열해서, "무슨 문제였는지" 바로 보이게 함
        tag_rows = analysis_df[is_problem_place_tag]
        if len(tag_rows) > 0 and name_col_analysis and name_col_analysis in tag_rows.columns:
            list_html = "<div style='display:flex; flex-direction:column; gap:6px;'>"
            for _, trow in tag_rows.iterrows():
                t_name = str(trow.get(name_col_analysis, ""))
                t_result = str(trow.get(result_col, "")) if result_col else ""
                t_tag = "과거 문제 장소" if bool(is_past_problem_place.loc[trow.name]) else "문제 장소"
                tag_color = "#8e44ad" if t_tag == "과거 문제 장소" else "#c0392b"
                list_html += (
                    f"<div style='border-left:4px solid {tag_color}; padding:6px 10px; background:#fafafa;'>"
                    f"<span style='font-size:15px; font-weight:800; color:#111;'>{t_name}</span> "
                    f"<span style='font-size:12px; font-weight:700; color:{tag_color};'>· {t_tag}</span><br>"
                    f"<span style='font-size:14px; color:#333;'>{t_result if t_result else '(점검결과 미기재)'}</span>"
                    "</div>"
                )
            list_html += "</div>"
            st.markdown(list_html, unsafe_allow_html=True)
    else:
        st.markdown("<p style='font-size:16px;color:#111;'>비고에 '문제 장소' 태그가 아직 없습니다.</p>", unsafe_allow_html=True)

    # 📌 [신규] 확인·조치 필요 기재 현황 — 문제 키워드 집계와 별도로, 점검결과·비고에 "확인 필요/조치 필요"가 적힌 기록만 따로 모아 표시
    st.markdown("#### ⓪-2 확인·조치 필요 기재 현황 <span style='font-size:14px;color:#555;font-weight:400;'>(문제 집계와 별도)</span>", unsafe_allow_html=True)
    import html as _html2
    TODO_TERMS = ["확인 필요", "조치 필요"]
    todo_mask = analysis_df["__유효결과"].apply(
        lambda t: any(term in t for term in TODO_TERMS) and not any(neg in t for neg in NEGATION_TERMS)
    )
    todo_rows = analysis_df[todo_mask]
    st.markdown(
        "<div style='border:3px solid #e67e22; border-radius:10px; padding:10px 14px; background:#fffaf3; display:inline-block; min-width:220px;'>"
        "<div style='font-size:15px; font-weight:700; color:#e67e22;'>확인·조치 필요 기재</div>"
        f"<div style='font-size:28px; font-weight:900; color:#111;'>{len(todo_rows)}건</div></div>",
        unsafe_allow_html=True,
    )
    if len(todo_rows) > 0:
        _date_col_todo = next((c for c in col_order if "일" in c or "날짜" in c), None)
        with st.expander(f"📋 확인·조치 필요 {len(todo_rows)}건 — 목록 보기", expanded=False):
            todo_html = "<div style='display:flex; flex-direction:column; gap:6px;'>"
            for _, trow in todo_rows.iterrows():
                t_no = trow.get("NO", "")
                t_name = trow["__시설라벨"] if "__시설라벨" in todo_rows.columns else (trow.get(name_col_analysis, "") if name_col_analysis else "")
                t_date = trow.get(_date_col_todo, "") if _date_col_todo else ""
                t_text = str(trow.get("__유효결과", ""))
                for term in TODO_TERMS:
                    t_text = t_text.replace(term, f"\u0000{term}\u0001")
                t_text = _html2.escape(t_text).replace("\u0000", "<b style='color:#e67e22;'>").replace("\u0001", "</b>")
                todo_html += (
                    "<div style='border-left:4px solid #e67e22; padding:6px 10px; background:#fafafa;'>"
                    f"<span style='font-size:13px; color:#666;'>NO {t_no} · {t_date}</span><br>"
                    f"<span style='font-size:15px; font-weight:800; color:#111;'>{_html2.escape(str(t_name))}</span><br>"
                    f"<span style='font-size:14px; color:#333;'>{t_text}</span>"
                    "</div>"
                )
            todo_html += "</div>"
            st.markdown(todo_html, unsafe_allow_html=True)

    # 🎨 표를 크고 진하게 보여주기 위한 공통 HTML 렌더러 (Streamlit 기본 표는 글씨가 작고 흐려서 커스텀)
    #    ⚠️ 마크다운이 들여쓰기된 줄을 코드블럭으로 오인하지 않도록, HTML을 줄바꿈/들여쓰기 없이 한 줄로 이어붙임
    def render_bold_bar_table(pairs, unit="건", bar_color="#d64545"):
        if not pairs:
            return "<p style='font-size:16px;color:#111;'>해당 데이터가 없습니다.</p>"
        max_v = max(v for _, v in pairs)
        rows_html = ""
        for label, val in pairs:
            pct = int(val / max_v * 100) if max_v > 0 else 0
            rows_html += (
                "<tr>"
                f"<td style='padding:10px 12px; font-size:17px; font-weight:700; color:#111; white-space:nowrap;'>{label}</td>"
                "<td style='padding:10px 12px; width:100%;'>"
                "<div style='background:#eee; border-radius:6px; height:22px; width:100%; position:relative;'>"
                f"<div style='background:{bar_color}; height:22px; border-radius:6px; width:{pct}%;'></div>"
                "</div></td>"
                f"<td style='padding:10px 12px; font-size:17px; font-weight:800; color:#111; white-space:nowrap; text-align:right;'>{val}{unit}</td>"
                "</tr>"
            )
        return f"<table style='width:100%; border-collapse:collapse; background:#fff;'>{rows_html}</table>"

    col_a, col_b = st.columns(2)

    with col_a:
        st.markdown("#### ① 문제 키워드 빈도 <span style='font-size:14px;color:#555;font-weight:400;'>(점검결과·비고 기준)</span>", unsafe_allow_html=True)
        kw_counts = {}
        for label, terms in PROBLEM_KEYWORD_GROUPS:
            cnt = int(problem_rows_all["__유효결과"].apply(lambda t, _l=label: group_match(_l, t)).sum())
            if cnt > 0:
                kw_counts[label] = cnt
        kw_pairs = sorted(kw_counts.items(), key=lambda x: -x[1])
        st.markdown(render_bold_bar_table(kw_pairs, unit="건", bar_color="#d64545"), unsafe_allow_html=True)

        # 📋 [신규] 키워드별 해당 기록 목록 — "13건이 어떤 시설물인지" 바로 확인 (건수와 목록은 같은 규칙으로 계산되어 항상 일치)
        import html as _html
        _date_col_kw = next((c for c in col_order if "일" in c or "날짜" in c), None)
        for kw_label, kw_cnt in kw_pairs:
            kw_terms = dict(PROBLEM_KEYWORD_GROUPS)[kw_label]
            kw_rows = problem_rows_all[problem_rows_all["__유효결과"].apply(lambda t, _l=kw_label: group_match(_l, t))]
            with st.expander(f"📋 {kw_label} {kw_cnt}건 — 목록 보기", expanded=False):
                kw_html = "<div style='display:flex; flex-direction:column; gap:6px;'>"
                for _, krow in kw_rows.iterrows():
                    k_no = krow.get("NO", "")
                    k_name = krow["__시설라벨"] if "__시설라벨" in kw_rows.columns else (krow.get(name_col_analysis, "") if name_col_analysis else "")
                    k_date = krow.get(_date_col_kw, "") if _date_col_kw else ""
                    k_text = str(krow.get("__유효결과", ""))
                    for term in kw_terms:  # 해당 문구를 굵은 붉은색으로 강조
                        k_text = k_text.replace(term, f"\u0000{term}\u0001")
                    k_text = _html.escape(k_text).replace("\u0000", "<b style='color:#c0392b;'>").replace("\u0001", "</b>")
                    kw_html += (
                        "<div style='border-left:4px solid #d64545; padding:6px 10px; background:#fafafa;'>"
                        f"<span style='font-size:13px; color:#666;'>NO {k_no} · {k_date}</span><br>"
                        f"<span style='font-size:15px; font-weight:800; color:#111;'>{_html.escape(str(k_name))}</span><br>"
                        f"<span style='font-size:14px; color:#333;'>{k_text}</span>"
                        "</div>"
                    )
                kw_html += "</div>"
                st.markdown(kw_html, unsafe_allow_html=True)

    with col_b:
        st.markdown("#### ② 반복 확인된 문제 시설물 <span style='font-size:14px;color:#555;font-weight:400;'>(2회 이상)</span>", unsafe_allow_html=True)
        if "__시설라벨" in analysis_df.columns:
            repeat_counts = problem_rows_all["__시설라벨"].value_counts()
            repeat_counts = repeat_counts[(repeat_counts.index != "") & (repeat_counts >= 2)]
            repeat_pairs = list(repeat_counts.items())
            st.markdown(render_bold_bar_table(repeat_pairs, unit="회", bar_color="#c0392b"), unsafe_allow_html=True)
        else:
            st.markdown("<p style='font-size:16px;color:#111;'>시설명 항목을 찾을 수 없습니다.</p>", unsafe_allow_html=True)

    st.markdown("#### ③ 문제 다발 지역 <span style='font-size:14px;color:#555;font-weight:400;'>(점검결과·비고 기준)</span>", unsafe_allow_html=True)
    region_col = biz_col or area_col
    if region_col and region_col in problem_rows_all.columns and len(problem_rows_all) > 0:
        region_counts = problem_rows_all[region_col].value_counts()
        region_counts = region_counts[region_counts.index != ""]
        if len(region_counts) > 0:
            region_chart_df = region_counts.rename("건수").reset_index().rename(columns={"index": "지역"})
            region_chart_df.columns = ["지역", "건수"]

            # 🔧 가로 막대 + 굵고 큰 검정 글씨(라벨/숫자) + 막대 위에 숫자 직접 표시
            base = alt.Chart(region_chart_df).encode(
                x=alt.X("건수:Q", title="건수"),
                y=alt.Y("지역:N", sort="-x", title=None),
            )
            bars = base.mark_bar(cornerRadiusTopRight=4, cornerRadiusBottomRight=4).encode(
                color=alt.Color("건수:Q", scale=alt.Scale(scheme="orangered"), legend=None),
                tooltip=[alt.Tooltip("지역:N", title="지역"), alt.Tooltip("건수:Q", title="건수")],
            )
            labels = base.mark_text(align="left", dx=5, fontSize=15, fontWeight="bold", color="black").encode(
                text="건수:Q"
            )
            combo_chart = (bars + labels).properties(
                height=max(220, 34 * len(region_chart_df))
            ).configure_axis(
                labelFontSize=16,
                labelFontWeight="bold",
                labelColor="black",
                titleFontSize=14,
                titleColor="black",
                labelAngle=0,
                labelLimit=220,
            )
            st.altair_chart(combo_chart, use_container_width=True)
            top_region = region_counts.idxmax()
            st.markdown(
                f"<p style='font-size:16px;color:#111;'>💡 실제 문제가 가장 많이 확인된 곳: "
                f"<span style='font-weight:800;color:#c0392b;'>{top_region}</span> "
                f"({int(region_counts.max())}건)</p>",
                unsafe_allow_html=True,
            )
        else:
            st.info("지역별로 집계할 문제 기록이 아직 없습니다.")
    else:
        st.info("사업처/지역 항목을 찾을 수 없거나, 점검결과·비고 기준으로 문제로 분류된 기록이 없습니다.")

    # ==========================================================
    # 📚 [신규] 시설물별 점검 이력 누적 조회 — 문제 여부와 무관하게 반복 점검된 시설물의 전체 변화 흐름을 확인
    # ==========================================================
    st.markdown("#### ④ 시설물별 점검 이력 <span style='font-size:14px;color:#555;font-weight:400;'>(같은 시설의 과거 기록을 시간순으로 누적 확인)</span>", unsafe_allow_html=True)

    date_col_analysis = next((c for c in col_order if "일" in c or "날짜" in c), None)
    type_col_analysis = next((c for c in col_order if "유형" in c), None)

    if "__시설라벨" in analysis_df.columns:
        # 🔧 이름만으로 묶으면 "좌안1번"처럼 다른 하천의 동명 시설물 이력이 섞일 수 있어, 지역을 붙인 라벨 기준으로 구분
        all_repeat_counts = analysis_df["__시설라벨"].value_counts()
        all_repeat_counts = all_repeat_counts[(all_repeat_counts.index != "") & (all_repeat_counts >= 2)]

        if len(all_repeat_counts) > 0:
            history_options = [f"{name} ({cnt}회 점검)" for name, cnt in all_repeat_counts.items()]
            selected_history = st.selectbox(
                "이력을 확인할 시설물을 선택하세요 (2회 이상 점검된 시설물만 표시):",
                history_options,
                key="history_facility_select",
            )
            selected_name = selected_history.rsplit(" (", 1)[0]

            hist_cols = [c for c in [date_col_analysis, type_col_analysis, content_col, result_col, bigo_col] if c and c in analysis_df.columns]
            hist_df = analysis_df[analysis_df["__시설라벨"] == selected_name][hist_cols].copy()
            if date_col_analysis and date_col_analysis in hist_df.columns:
                hist_df = hist_df.sort_values(date_col_analysis)

            # 🎨 시간순 타임라인 형태로, 문제 발견된 회차는 붉게 강조해서 변화 흐름이 한눈에 보이게 표시
            timeline_html = "<div style='display:flex; flex-direction:column; gap:8px;'>"
            for _, hrow in hist_df.iterrows():
                h_date = str(hrow.get(date_col_analysis, "")) if date_col_analysis else ""
                h_type = str(hrow.get(type_col_analysis, "")) if type_col_analysis else ""
                h_content = str(hrow.get(content_col, "")) if content_col else ""
                h_result = str(hrow.get(result_col, "")) if result_col else ""
                h_bigo = str(hrow.get(bigo_col, "")) if bigo_col else ""
                # 🔧 비고에 "문제 장소" 태그가 있으면, 점검결과에 키워드가 없어도 문제로 인정 (①~③, ⓪-1과 동일한 규칙)
                h_has_tag = "문제 장소" in h_bigo
                is_prob = h_has_tag or is_real_problem(((h_result if h_result and h_result != h_content else "") + " " + h_bigo).strip())
                border_color = "#c0392b" if is_prob else "#ccc"
                badge = "🔴 문제 확인" if is_prob else "⚪ 이상 없음/미기재"
                timeline_html += (
                    f"<div style='border-left:5px solid {border_color}; padding:10px 14px; background:#fafafa;'>"
                    f"<div style='font-size:15px; font-weight:800; color:#111;'>{h_date} "
                    f"<span style='font-size:13px; font-weight:600; color:#555;'>· {h_type}</span> "
                    f"<span style='float:right; font-size:13px; font-weight:700; color:{border_color};'>{badge}</span></div>"
                    f"<div style='font-size:15px; color:#222; margin-top:4px;'><b>내용:</b> {h_content if h_content else '(없음)'}</div>"
                    f"<div style='font-size:15px; color:#222;'><b>결과:</b> {h_result if h_result else '(미기재)'}</div>"
                    f"<div style='font-size:15px; color:#222;'><b>비고:</b> {h_bigo if h_bigo else '(없음)'}</div>"
                    "</div>"
                )
            timeline_html += "</div>"
            st.markdown(timeline_html, unsafe_allow_html=True)
        else:
            st.markdown("<p style='font-size:16px;color:#111;'>아직 2회 이상 반복 점검된 시설물이 없습니다.</p>", unsafe_allow_html=True)
    else:
        st.markdown("<p style='font-size:16px;color:#111;'>시설명 항목을 찾을 수 없습니다.</p>", unsafe_allow_html=True)

    st.markdown(
        "<p style='font-size:13px;color:#888;'>⚠️ 이 분석은 규칙 기반 키워드 매칭(참고용)입니다 — "
        "실제 조치 여부나 심각도는 담당자 확인이 필요합니다.</p>",
        unsafe_allow_html=True,
    )
