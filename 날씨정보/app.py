import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

_BASE_DIR = Path(__file__).resolve().parent
load_dotenv(_BASE_DIR / ".env")
load_dotenv(_BASE_DIR.parent / ".env")

ASOS_URL = "http://apis.data.go.kr/1360000/AsosDalyInfoService/getWthrDataList"
MID_FCST_URL = "http://apis.data.go.kr/1360000/MidFcstInfoService/getMidFcst"
MID_LAND_URL = "http://apis.data.go.kr/1360000/MidFcstInfoService/getMidLandFcst"

STATIONS = {
    "108": {"name": "서울", "regLand": "11B00000", "regTa": "11B10101", "stnMid": "109"},
    "112": {"name": "인천", "regLand": "11B00000", "regTa": "11B20201", "stnMid": "109"},
    "119": {"name": "수원", "regLand": "11B00000", "regTa": "11B20601", "stnMid": "109"},
    "105": {"name": "강릉", "regLand": "11D20000", "regTa": "11D20501", "stnMid": "105"},
    "133": {"name": "대전", "regLand": "11C20000", "regTa": "11C20401", "stnMid": "133"},
    "239": {"name": "세종", "regLand": "11C20000", "regTa": "11C20404", "stnMid": "133"},
    "146": {"name": "전주", "regLand": "11F10000", "regTa": "11F10201", "stnMid": "146"},
    "156": {"name": "광주", "regLand": "11F20000", "regTa": "11F20501", "stnMid": "156"},
    "143": {"name": "대구", "regLand": "11H10000", "regTa": "11H10701", "stnMid": "143"},
    "159": {"name": "부산", "regLand": "11H20000", "regTa": "11H20201", "stnMid": "159"},
    "152": {"name": "울산", "regLand": "11H20000", "regTa": "11H20101", "stnMid": "159"},
    "184": {"name": "제주", "regLand": "11G00000", "regTa": "11G00201", "stnMid": "184"},
}

app = Flask(__name__)

_cache: dict = {"data": None, "key": None, "fetched_at": 0.0}
CACHE_TTL = 3600


def get_api_keys(env_names: list[str]) -> list[str]:
    keys: list[str] = []
    for name in env_names:
        value = os.getenv(name, "").strip()
        if value and value not in keys:
            keys.append(value)
    fallback = os.getenv("DATA_GO_KR_SERVICE_KEY", "").strip()
    if fallback and fallback not in keys:
        keys.append(fallback)
    return keys


def _normalize_items(raw) -> list[dict]:
    if not raw:
        return []
    if isinstance(raw, list):
        return raw
    return [raw]


def _is_ok_code(code) -> bool:
    return str(code) in {"0", "00"}


def _api_get(url: str, params: dict, keys: list[str]) -> dict:
    if not keys:
        raise RuntimeError("API 인증키가 설정되지 않았습니다.")

    last_error = None
    for key in keys:
        query = urllib.parse.urlencode({**params, "serviceKey": key}, safe="=", encoding="utf-8")
        req = urllib.request.Request(
            f"{url}?{query}",
            headers={"User-Agent": "Mozilla/5.0 (compatible; WeatherDashboard/1.0)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            header = payload.get("response", {}).get("header", {})
            if _is_ok_code(header.get("resultCode")):
                return payload
            last_error = header.get("resultMsg", "API 오류")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            last_error = f"HTTP {exc.code}: {body[:120]}"
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError) as exc:
            last_error = str(exc)

    raise RuntimeError(last_error or "API 호출 실패")


def fetch_asos_daily(keys: list[str], start_dt: str, end_dt: str, stn_id: str) -> list[dict]:
    params = {
        "numOfRows": 1000,
        "pageNo": 1,
        "dataType": "JSON",
        "dataCd": "ASOS",
        "dateCd": "DAY",
        "startDt": start_dt,
        "endDt": end_dt,
        "stnIds": stn_id,
    }
    first = _api_get(ASOS_URL, params, keys)
    body = first.get("response", {}).get("body", {})
    total = int(body.get("totalCount") or 0)
    items = _normalize_items(body.get("items", {}).get("item"))
    page_no = 2

    while len(items) < total:
        params["pageNo"] = page_no
        payload = _api_get(ASOS_URL, params, keys)
        page_items = _normalize_items(
            payload.get("response", {}).get("body", {}).get("items", {}).get("item")
        )
        if not page_items:
            break
        items.extend(page_items)
        page_no += 1

    return items


def _latest_tm_fc() -> str:
    now = datetime.now()
    if now.hour >= 18:
        base = now.replace(hour=18, minute=0, second=0, microsecond=0)
    elif now.hour >= 6:
        base = now.replace(hour=6, minute=0, second=0, microsecond=0)
    else:
        base = (now - timedelta(days=1)).replace(hour=18, minute=0, second=0, microsecond=0)
    return base.strftime("%Y%m%d%H%M")


def fetch_mid_outlook(keys: list[str], stn_mid: str, tm_fc: str) -> dict | None:
    payload = _api_get(
        MID_FCST_URL,
        {"numOfRows": 10, "pageNo": 1, "dataType": "JSON", "stnId": stn_mid, "tmFc": tm_fc},
        keys,
    )
    items = _normalize_items(payload.get("response", {}).get("body", {}).get("items", {}).get("item"))
    return items[0] if items else None


def fetch_mid_land(keys: list[str], reg_id: str, tm_fc: str) -> dict | None:
    payload = _api_get(
        MID_LAND_URL,
        {"numOfRows": 10, "pageNo": 1, "dataType": "JSON", "regId": reg_id, "tmFc": tm_fc},
        keys,
    )
    items = _normalize_items(payload.get("response", {}).get("body", {}).get("items", {}).get("item"))
    return items[0] if items else None


def _parse_mid_rain_probs(item: dict, is_6am: bool) -> list[dict]:
    if not item:
        return []

    slots: list[tuple[str, str, str | None]] = []
    if is_6am:
        slots = [
            ("4일 후", "오전", "rnSt4Am"),
            ("4일 후", "오후", "rnSt4Pm"),
        ]
    slots += [
        ("5일 후", "오전", "rnSt5Am"),
        ("5일 후", "오후", "rnSt5Pm"),
        ("6일 후", "오전", "rnSt6Am"),
        ("6일 후", "오후", "rnSt6Pm"),
        ("7일 후", "오전", "rnSt7Am"),
        ("7일 후", "오후", "rnSt7Pm"),
        ("8일 후", "종일", "rnSt8"),
        ("9일 후", "종일", "rnSt9"),
        ("10일 후", "종일", "rnSt10"),
    ]

    result = []
    for day_label, period, key in slots:
        value = item.get(key)
        if value in (None, ""):
            continue
        wf_key = key.replace("rnSt", "wf")
        result.append(
            {
                "label": f"{day_label} {period}",
                "probability": int(value),
                "weather": item.get(wf_key, ""),
            }
        )
    return result


def _parse_rain(value) -> float:
    if value is None or value == "":
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _week_label(dt: datetime) -> str:
    week_in_month = (dt.day - 1) // 7 + 1
    return f"{dt.month}월 {week_in_month}주"


def _aggregate_daily_items(items: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    daily: list[dict] = []
    weekly_map: dict[str, float] = defaultdict(float)
    monthly_map: dict[str, float] = defaultdict(float)

    for item in sorted(items, key=lambda x: x.get("tm", "")):
        tm = item.get("tm", "")
        if not tm:
            continue
        dt = datetime.strptime(tm, "%Y-%m-%d")
        rain = _parse_rain(item.get("sumRn"))
        week_key = _week_label(dt)
        month_key = f"{dt.month}월"

        daily.append(
            {
                "date": tm,
                "dateLabel": f"{dt.month}/{dt.day}",
                "weekday": ["월", "화", "수", "목", "금", "토", "일"][dt.weekday()],
                "rainfall": rain,
                "avgTa": item.get("avgTa"),
                "maxTa": item.get("maxTa"),
                "minTa": item.get("minTa"),
            }
        )
        weekly_map[week_key] += rain
        monthly_map[month_key] += rain

    week_order = sorted(
        weekly_map.keys(),
        key=lambda label: (int(label.split("월")[0]), int(label.split(" ")[1][0])),
    )
    month_order = sorted(monthly_map.keys(), key=lambda label: int(label.replace("월", "")))

    weekly = [{"label": label, "rainfall": round(weekly_map[label], 1)} for label in week_order]
    monthly = [{"label": label, "rainfall": round(monthly_map[label], 1)} for label in month_order]
    return daily, weekly, monthly


def _generate_demo_daily(year: int, stn_id: str) -> list[dict]:
    rng = random.Random(f"{year}-{stn_id}")
    bias = {"184": 1.8, "159": 1.4, "152": 1.3}.get(stn_id, 1.0)
    daily: list[dict] = []
    current = datetime(year, 7, 1)
    end = datetime(year, 8, 31)
    while current <= end:
        rain = round(rng.uniform(0.5, 45) * bias, 1) if rng.random() < 0.35 else 0.0
        daily.append({"tm": current.strftime("%Y-%m-%d"), "sumRn": str(rain)})
        current += timedelta(days=1)
    return daily


def build_dashboard(year: int = 2025, stn_id: str = "108", force_refresh: bool = False) -> dict:
    asos_keys = get_api_keys(["DATA_GO_KR_ASOS_KEY", "DATA_GO_KR_SERVICE_KEY"])
    mid_keys = get_api_keys(["DATA_GO_KR_MID_FCST_KEY", "DATA_GO_KR_SERVICE_KEY"])

    cache_key = f"{year}:{stn_id}"
    now = time.time()
    if (
        not force_refresh
        and _cache["data"]
        and _cache["key"] == cache_key
        and now - _cache["fetched_at"] < CACHE_TTL
    ):
        return _cache["data"]

    station = STATIONS.get(stn_id, STATIONS["108"])
    start_dt = f"{year}0701"
    end_dt = f"{year}0831"

    asos_demo = False
    asos_error = None
    stn_nm = station["name"]

    try:
        items = fetch_asos_daily(asos_keys, start_dt, end_dt, stn_id)
        if items:
            stn_nm = items[0].get("stnNm", stn_nm)
    except Exception as exc:
        asos_demo = True
        asos_error = str(exc)
        items = _generate_demo_daily(year, stn_id)

    daily, weekly, monthly = _aggregate_daily_items(items)
    total_rain = sum(d["rainfall"] for d in daily)
    rainy_days = sum(1 for d in daily if d["rainfall"] > 0)
    max_day = max(daily, key=lambda d: d["rainfall"]) if daily else None

    tm_fc = _latest_tm_fc()
    is_6am = tm_fc.endswith("0600")
    mid_error = None
    mid_outlook = None
    mid_rain_probs: list[dict] = []

    try:
        outlook_item = fetch_mid_outlook(mid_keys, station["stnMid"], tm_fc)
        if outlook_item:
            mid_outlook = {
                "text": outlook_item.get("wfSv", "").replace("◦", "·"),
                "tmFc": tm_fc,
                "tmFcLabel": f"{tm_fc[:4]}-{tm_fc[4:6]}-{tm_fc[6:8]} {tm_fc[8:10]}:{tm_fc[10:12]}",
            }
        land_item = fetch_mid_land(mid_keys, station["regLand"], tm_fc)
        mid_rain_probs = _parse_mid_rain_probs(land_item, is_6am)
    except Exception as exc:
        mid_error = str(exc)

    result = {
        "year": year,
        "period": f"{year}년 7월 ~ 8월",
        "stnId": stn_id,
        "stnNm": stn_nm,
        "regLand": station["regLand"],
        "stations": [{"id": k, "name": v["name"]} for k, v in STATIONS.items()],
        "asosDemo": asos_demo,
        "asosNote": (
            "ASOS 일자료 API 활용신청이 필요하여 샘플 강수량을 표시합니다."
            if asos_demo
            else None
        ),
        "asosError": asos_error,
        "midError": mid_error,
        "summary": {
            "totalRainfall": round(total_rain, 1),
            "rainyDays": rainy_days,
            "totalDays": len(daily),
            "avgDaily": round(total_rain / len(daily), 1) if daily else 0,
            "maxDay": {
                "date": max_day["date"] if max_day else None,
                "rainfall": max_day["rainfall"] if max_day else 0,
            },
        },
        "daily": daily,
        "weekly": weekly,
        "monthly": monthly,
        "midOutlook": mid_outlook,
        "midRainProbs": mid_rain_probs,
        "dataSources": [
            "기상청 지상(종관, ASOS) 일자료 조회서비스 · getWthrDataList",
            "기상청 중기예보 조회서비스 · getMidFcst / getMidLandFcst",
        ],
        "cachedAt": datetime.now().isoformat(timespec="seconds"),
    }

    _cache["data"] = result
    _cache["key"] = cache_key
    _cache["fetched_at"] = now
    return result


@app.route("/")
def index():
    return render_template("dashboard.html")


@app.route("/api/precipitation")
def api_precipitation():
    try:
        year = int(request.args.get("year", 2025))
        stn_id = request.args.get("stnId", "108")
        force = request.args.get("refresh") == "1"
        data = build_dashboard(year, stn_id, force_refresh=force)
        return jsonify({"ok": True, **data})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


if __name__ == "__main__":
    app.run(debug=True, port=5052)
