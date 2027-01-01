from fastapi import Depends, FastAPI, Request, HTTPException, Query
from fastapi.responses import HTMLResponse, StreamingResponse, JSONResponse
import io
import os
import tempfile
import random
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
import asyncio
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional, Tuple
import re
import time

import scraper
import portfolio_manager
import recent_stocks_manager
import history_manager
from investment_policy_manager import InvestmentPolicyManager
from llm_service import LLMDiagnosisService
import json
import logging
import sqlite3
from market_calendar import is_jp_market_holiday, get_previous_business_day

# --- ロギング設定 ---
logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)
# --------------------

# --- クールダウン設定 ---
# 以前は過度なスクレイピングを防ぐために10分間の制限を設けていましたが、
# 現在はDBキャッシュ（スマートキャッシュ）により、必要な時のみスクレイピングを行う仕様に
# 進化したため、この制限を解除しました。
last_full_update_time: Optional[datetime] = None
UPDATE_COOLDOWN = timedelta(seconds=0) # 制限なし

async def check_update_cooldown():
    """全件更新APIのクールダウンをチェックする依存関係（現在は無効化されています）"""
    pass
# --------------------

app = FastAPI()

# --- 定数 ---
ACCOUNT_TYPES = ["特定口座", "一般口座", "新NISA", "旧NISA"]
ASSET_TYPES = ["jp_stock", "investment_trust", "us_stock"]


# --- ハイライトルールの読み込み ---
HIGHLIGHT_RULES = {}
try:
    with open("highlight_rules.json", "r", encoding="utf-8") as f:
        HIGHLIGHT_RULES = json.load(f)
except (FileNotFoundError, json.JSONDecodeError) as e:
    logger.warning(f"highlight_rules.json の読み込みに失敗しました。デフォルト値で動作します。: {e}")

def get_config(path: str, default: Any) -> Any:
    """
    ドット区切りのパスで設定を取得する。
    例: get_config("buy_signal.thresholds.rsi_oversold", 30.0)
    """
    keys = path.split(".")
    val = HIGHLIGHT_RULES
    for k in keys:
        if isinstance(val, dict) and k in val:
            val = val[k]
        else:
            return default
    
    # 期待される型へのキャスト
    try:
        if isinstance(default, float): return float(val)
        if isinstance(default, int): return int(val)
    except (ValueError, TypeError):
        return default
    return val

# --- 税金設定の読み込み ---
TAX_CONFIG = {}
try:
    with open("tax_config.json", "r", encoding="utf-8") as f:
        TAX_CONFIG = json.load(f)
except (FileNotFoundError, json.JSONDecodeError) as e:
    logger.warning(f"tax_config.json の読み込みに失敗しました。税金計算は行われません。: {e}")

# --- 証券会社リストの読み込み ---
SECURITY_COMPANIES = []
try:
    with open("security_companies.json", "r", encoding="utf-8") as f:
        SECURITY_COMPANIES = json.load(f)
except (FileNotFoundError, json.JSONDecodeError) as e:
    logger.warning(f"security_companies.json の読み込みに失敗しました。デフォルト値で動作します。: {e}")
    SECURITY_COMPANIES = ["その他"]

# 静的ファイルのマウント
app.mount("/static", StaticFiles(directory="static"), name="static")

# テンプレートの設定
templates = Jinja2Templates(directory="templates")

# --- Pydanticモデル ---
class Asset(BaseModel):
    code: str # asset_typeは自動判定するため不要に

class StockCodesToDelete(BaseModel):
    codes: List[str]

class CSVDownloadRequest(BaseModel):
    codes: Optional[List[str]] = None

class HoldingData(BaseModel):
    account_type: str
    purchase_price: float
    quantity: float
    security_company: Optional[str] = None
    memo: Optional[str] = None

class SellHoldingRequest(BaseModel):
    quantity: float
    sell_price: float
    sold_date: Optional[str] = None
    fee: Optional[float] = 0.0

class AdjustReinvestmentPoolRequest(BaseModel):
    balance: float
    currency: Optional[str] = "JPY"

# --- 購入注目フラグの表示設定 ---
# --- 購入注目フラグの表示設定 ---
BUY_SIGNAL_DISPLAY = get_config("buy_signal.display", {
    "level_1": {
        "icon": "🟡",
        "icon_diamond": "💎🟡",
        "label": "注目",
        "recommended_action": "監視開始。短期的な底値圏に到達しました。",
        "current_status": "短期指標が「売られすぎ」の水準に達しており、反転の準備段階にあります。"
    },
    "level_2": {
        "icon": "🔥",
        "icon_diamond": "💎🔥",
        "label": "チャンス",
        "recommended_action": "打診買い・追撃買い。短期リバウンドの初動です。",
        "current_status": "短期的な売られすぎから、トレンドが上向き始めた兆候があります。"
    }
})

# --- 売却シグナルの表示設定 ---
SELL_SIGNAL_DISPLAY = get_config("sell_signal.display", {
    "level_1": {
        "icon": "⚠️",
        "label": "過熱気味",
        "recommended_action": "新規買い自粛・一部利確。利益確定の出口戦略を検討すべきです。",
        "current_status": "短期的な「買われすぎ」の状態です。いつ調整が入ってもおかしくない過熱感があります。"
    },
    "level_2": {
        "icon": "🚨",
        "label": "ピークアウト",
        "recommended_action": "利益確定を最優先。欲張らずに利益を確保しましょう。",
        "current_status": "上昇トレンドが折れた可能性が高いです。下落転換の初期サインと考えられます。"
    },
    "level_3": {
        "icon": "🌀",
        "label": "トレンド崩壊",
        "recommended_action": "逆張り・仕込み検討。業績が良ければ将来の仕込み場です。",
        "current_status": "75日移動平均線から大きく下方乖離しており、中長期的にトレンドが崩れた状態です。"
    },
    "level_4": {
        "icon": "📉",
        "label": "落ちるナイフ",
        "recommended_action": "手出し無用。長期下降トレンドの真っ只中です。優良株であっても安易なリバウンド狙いは避け、底打ち（200日線の回復）を確認してください。",
        "current_status": "200日移動平均線を大きく下回っており、マクロな資金抜けが続いています。非常に高い継続下落リスクがあります。"
    }
})

# --- 購入シグナルの表示設定 ---

def calculate_sell_signal(stock_data: dict) -> Optional[dict]:
    """
    売却シグナル（過熱・調整フラグ）を判定する。
    """
    if stock_data.get("asset_type") != "jp_stock":
        return None

    reasons = []
    is_level1 = False # 過熱気味
    is_level2 = False # ピークアウト
    is_level3 = False # 長期調整

    # --- 共通データの取得 ---
    rsi_14 = stock_data.get("rsi_14")
    rsi_14_prev = stock_data.get("rsi_14_prev")
    rci_26 = stock_data.get("rci_26")

    # 価格と移動平均
    price = 0.0
    try:
        price_val = stock_data.get("price")
        if isinstance(price_val, str): price_val = price_val.replace(',', '')
        price = float(price_val or 0)
    except (ValueError, TypeError): pass

    ma_5 = stock_data.get("moving_average_5")
    ma_25 = stock_data.get("moving_average_25")
    ma_75 = stock_data.get("moving_average_75")
    ma_200 = stock_data.get("ma200")

    # --- Level 4: 落ちるナイフ (長期下降トレンド) ---
    # 最も緊急かつ重大なリスクとして最優先で判定
    is_level4 = False
    if price > 0 and ma_200:
        deviation_200 = (price - ma_200) / ma_200 * 100
        if deviation_200 <= -5.0:
            is_level4 = True
            reasons.append(f"長期下降トレンド(200日線乖離 {deviation_200:.1f}%)")

    # 25日乖離率
    deviation_25 = 0.0
    if price > 0 and ma_25:
        deviation_25 = (price - ma_25) / ma_25 * 100

    # --- Level 1: 過熱気味 (買われすぎ) ---
    rsi_overbought = get_config("sell_signal.thresholds.rsi_overbought", 75.0)
    if rsi_14 is not None and rsi_14 >= rsi_overbought:
        is_level1 = True
        reasons.append(f"RSI買われすぎ({rsi_14:.1f})")

    rci_top = get_config("sell_signal.thresholds.rci_top", 85.0)
    if rci_26 is not None and rci_26 >= rci_top:
        is_level1 = True
        reasons.append(f"RCI高値圏({rci_26:.1f})")

    dev_overbought = get_config("sell_signal.thresholds.deviation_overbought", 15.0)
    if deviation_25 >= dev_overbought:
        is_level1 = True
        reasons.append(f"25日乖離過大({deviation_25:.1f}%)")

    # --- Level 2: ピークアウト (過熱からの反転) ---
    if is_level1:
        # 25日線を価格が下回る (5日線から格上げ)
        if price > 0 and ma_25 and price < ma_25:
            is_level2 = True
            reasons.append("25日線割れ")

        # 中期DC (25日 / 75日)
        ma_25_prev = stock_data.get("moving_average_25_prev")
        ma_75_prev = stock_data.get("moving_average_75_prev")
        if ma_25 and ma_75 and ma_25_prev and ma_75_prev:
            if ma_25_prev >= ma_75_prev and ma_25 < ma_75:
                is_level2 = True
                reasons.append("⚔️中期DC(25/75)")

        # RSIが前日比で低下
        if rsi_14 is not None and rsi_14_prev is not None and rsi_14 < rsi_14_prev:
            is_level2 = True
            reasons.append("RSIピークアウト")

    # --- Level 3: 長期調整 (トレンド崩壊) ---
    if price > 0 and ma_75 and price < ma_75:
        is_level3 = True
        reasons.append("75日線割れ(長期調整)")

    # レベルの決定 (緊急度・判断の明確さを優先)
    # 1. 落ちるナイフ (Lv4): 長期下降トレンドであり、手出し無用の最優先リスク。
    # 2. ピークアウト (Lv2): 反転下落の初動であり、売却アクションの緊急度が高い。
    # 3. 加熱気味 (Lv1): まだ上がっているが、買われすぎの状態。
    # 4. トレンド崩壊 (Lv3): 75日線割れ。
    level = 0
    if is_level4:
        level = 4
    elif is_level2:
        level = 2
    elif is_level1:
        level = 1
    elif is_level3:
        level = 3

    if level == 0:
        return None

    config = SELL_SIGNAL_DISPLAY[f"level_{level}"]
    
    # 選択されたレベルにふさわしい理由のみをフィルタリング（混乱を防ぐため）
    # ただし、裏側の事実はすべて reasons に残す
    return {
        "level": level,
        "icon": config["icon"],
        "label": config["label"],
        "recommended_action": config.get("recommended_action", ""),
        "current_status": config.get("current_status", ""),
        "reasons": reasons
    }

def _categorize_industry_fx_sensitivity(industry: str) -> dict:
    """
    業種名から為替感受性（輸出感応度高 🚗 / 内需型 🛡️ / 中立）を判定する。
    """
    if not industry or industry in ["N/A", "--", ""]:
        return {"type": "neutral", "label": "", "icon": "", "description": ""}

    fx_config = get_config("fx_monitoring", {})
    export_industries = fx_config.get("export_heavy_industries", [
        "輸送用機器", "電気機器", "精密機器", "機械", "化学", "卸売業", "ガラス・土石製品", "ゴム製品"
    ])
    domestic_industries = fx_config.get("domestic_benefit_industries", [
        "電力・ガス業", "陸運業", "空運業", "食料品", "小売業", "情報・通信業", "サービス業", "パルプ・紙", "倉庫・運輸関連業"
    ])

    if any(ind in industry for ind in export_industries):
        return {
            "type": "export_risk",
            "label": "為替感応高",
            "icon": "🚗",
            "description": "輸出集中セクター。円高進行時に為替差損・業績下振れリスクに注意が必要です。"
        }
    if any(ind in industry for ind in domestic_industries):
        return {
            "type": "domestic_benefit",
            "label": "内需型",
            "icon": "🛡️",
            "description": "内需主導セクター。為替変動の影響を受けにくく、円高時に原材料・燃料コスト低減の追い風が期待できます。"
        }
    return {"type": "neutral", "label": "", "icon": "", "description": ""}

def calculate_buy_signal(stock_data: dict) -> Optional[dict]:
    """
    購入シグナル（注目フラグ）を判定する。
    """
    if stock_data.get("asset_type") != "jp_stock" or "score_details" not in stock_data:
        return None

    details = stock_data["score_details"]
    is_reliable = details.get("is_reliable", True)
    missing_items = details.get("missing_items", [])

    # ファンダメンタルズスコアの合計（11点満点）
    f_score = details.get("per", 0) + details.get("pbr", 0) + details.get("roe", 0) + \
              details.get("yield", 0) + details.get("consecutive_increase", 0) + \
              details.get("payout_ratio", 0)

    # 閾値を設定から取得
    f_min = get_config("buy_signal.thresholds.fundamental_min", 3)
    f_diamond = get_config("buy_signal.thresholds.fundamental_diamond", 4)

    # 判定不能シグナルの早期返却 (データ欠損があり、かつスコアが低い場合)
    if not is_reliable and f_score < f_min:
        return {
            "level": 0,
            "is_diamond": False,
            "is_contrarian": False,
            "is_unreliable": True,
            "icon": "🔘",
            "label": "判定不能",
            "recommended_action": "データ不足のため判定をスキップしました。",
            "current_status": f"以下の項目が取得できなかったため、正しく評価できていない可能性があります: {', '.join(missing_items)}",
            "reasons": ["重要データ欠損"]
        }

    # 共通条件：ファンダメンタルズ最小スコア
    if f_score < f_min:
        return None

    is_diamond = f_score >= f_diamond
    reasons = []

    # --- Level 1 判定条件 (売られすぎ) ---
    is_level1 = False

    rsi_threshold = get_config("buy_signal.thresholds.rsi_oversold", 30.0)
    rsi_14 = stock_data.get("rsi_14")
    if rsi_14 is not None and rsi_14 <= rsi_threshold:
        is_level1 = True
        reasons.append(f"RSI売られすぎ({rsi_14:.1f})")

    rci_threshold = get_config("buy_signal.thresholds.rci_bottom", -80.0)
    rci_26 = stock_data.get("rci_26")
    if rci_26 is not None and rci_26 <= rci_threshold:
        is_level1 = True
        reasons.append(f"RCI底値圏({rci_26:.1f})")

    fib_min = get_config("buy_signal.thresholds.fibonacci_min", 61.8)
    fib_max = get_config("buy_signal.thresholds.fibonacci_max", 78.6)
    
    fib_keys_short = ["fibonacci_3m", "fibonacci_6m"]
    fib_key_long = "fibonacci_1y"
    fib_short_hit = False
    fib_long_hit = False
    
    # 短期の判定
    for k in fib_keys_short:
        fib = stock_data.get(k)
        if fib and isinstance(fib, dict):
            ret = fib.get("retracement")
            if ret is not None and fib_min <= ret <= fib_max:
                is_level1 = True
                fib_short_hit = True
                reasons.append(f"フィボナッチ短期押し目({ret:.1f}%)")
                break

    # 長期の判定
    fib_l = stock_data.get(fib_key_long) or stock_data.get("fibonacci")
    if fib_l and isinstance(fib_l, dict):
        ret = fib_l.get("retracement")
        if ret is not None and fib_min <= ret <= fib_max:
            is_level1 = True
            fib_long_hit = True
            reasons.append(f"フィボナッチ長期押し目({ret:.1f}%)")

    is_fib_convergence = fib_short_hit and fib_long_hit

    # --- Level 2 判定条件 (反転確認) ---
    is_level2 = False
    level2_reasons = []

    if is_fib_convergence:
        is_level2 = True
        level2_reasons.append("Wフィボ(短期&長期一致)")

    # 中期GC (25日 / 75日)
    ma_25 = stock_data.get("moving_average_25")
    ma_75 = stock_data.get("moving_average_75")
    ma_25_prev = stock_data.get("moving_average_25_prev")
    ma_75_prev = stock_data.get("moving_average_75_prev")
    if ma_25 and ma_75 and ma_25_prev and ma_75_prev:
        if ma_25_prev <= ma_75_prev and ma_25 > ma_75:
            is_level2 = True
            level2_reasons.append("🔱中期GC(25/75)")

    # 25日線突破 (5日線から格上げ)
    price = 0.0
    try:
        price_val = stock_data.get("price")
        if isinstance(price_val, str): price_val = price_val.replace(',', '')
        price = float(price_val or 0)
        if price > 0 and ma_25 and price > ma_25:
            # 25日線を明確に上抜け、かつ「売られすぎ」からの回復であれば採用
            if is_level1:
                is_level2 = True
                level2_reasons.append("25日線突破")
    except (ValueError, TypeError): pass

    # RSIのボトムアウト (当日 > 前日)
    rsi_14_prev = stock_data.get("rsi_14_prev")
    if rsi_14 is not None and rsi_14_prev is not None and rsi_14 > rsi_14_prev:
        # RSI反転は「売られすぎ」の状態から発生した場合のみLv2とする
        if is_level1:
            is_level2 = True
            level2_reasons.append("RSI反転")

    # 最終判定：Lv1（売られすぎ）でも Lv2（反転イベント）でもない場合は非表示
    if not is_level1 and not is_level2:
        # スコアは高いがテクニカル指標が取れないためにレベル1にならない場合も「判定不能」を検討
        if not is_reliable:
            return {
                "level": 0, "is_diamond": is_diamond, "is_contrarian": False, "is_unreliable": True,
                "icon": "🔘", "label": "判定不能",
                "recommended_action": "テクニカル指標の一部が取得できませんでした。",
                "current_status": f"ファンダメンタルズは良好ですが、以下の指標が欠損しています: {', '.join(missing_items)}",
                "reasons": ["テクニカル欠損"]
            }
        return None

    level = 2 if is_level2 else 1
    config = BUY_SIGNAL_DISPLAY[f"level_{level}"]

    # ダイヤモンド判定を理由に追加
    if is_diamond:
        reasons.insert(0, f"高確信(ファンダ{f_diamond}点以上)")

    # --- 長期調整およびトレンド抑制の追加判定 ---
    label = config["label"]
    if not is_reliable:
        label += " (判定不完全)"

    recommended_action = config.get("recommended_action", "")
    current_status = config.get("current_status", "")
    if not is_reliable:
        current_status += f" 【注意】以下の項目が取得できていません: {', '.join(missing_items)}"

    # 配当利回りの安全なパース
    yield_val = 0.0
    yield_raw = stock_data.get("yield")
    if yield_raw not in [None, "N/A", "--", ""]:
        try:
            yield_val = float(str(yield_raw).replace('%', '').replace(',', ''))
        except (ValueError, TypeError):
            pass

    # 過去1年高低レンジにおける現在位置（Price Position）の算出
    price_position = None
    fib_1y = stock_data.get("fibonacci_1y")
    if fib_1y and isinstance(fib_1y, dict):
        ret = fib_1y.get("retracement")
        if ret is not None:
            price_position = 100.0 - ret  # 0% (最安値) 〜 100% (最高値)

    # 閾値を設定から取得
    pos_high_threshold = get_config("buy_signal.thresholds.price_position_high", 80.0)
    pos_low_threshold = get_config("buy_signal.thresholds.price_position_low", 20.0)
    yield_min_high = get_config("buy_signal.thresholds.yield_min_high_zone", 3.5)

    position_label = ""
    action_append = ""
    status_append = ""

    if price_position is not None:
        if price_position >= pos_high_threshold:
            if yield_val >= yield_min_high:
                position_label = "・高値圏(高利回り)"
                action_append = f"株価は過去1年の高値圏（現在位置: {price_position:.1f}%）ですが、業績拡大や増配に伴う健全な上昇であり、配当利回り（{yield_val:.2f}%）も魅力的な水準を維持しています。長期投資目的であれば打診買いを検討可能です。"
                status_append = f" 【高値圏・高利回り】株価は過去1年の高値圏にありますが、配当利回りは {yield_val:.2f}% と十分に高い水準をキープしています。"
                reasons.append(f"高値圏・高利回り({price_position:.1f}%, {yield_val:.2f}%)")
            else:
                position_label = "・高値警戒"
                action_append = f"株価は過去1年の高値圏（現在位置: {price_position:.1f}%）にあり、配当利回り（{yield_val:.2f}%）も低下しています。急な調整売りのリスクが高いため、押し目を待つか、慎重なエントリーを推奨します。"
                status_append = f" 【高値警戒】株価は過去1年の高値圏にあり、配当利回りは {yield_val:.2f}% と低めです。"
                reasons.append(f"過去1年高値警戒({price_position:.1f}%)")
        elif price_position <= pos_low_threshold:
            if yield_val >= yield_min_high:
                position_label = "・底値圏(高利回り)"
                action_append = f"株価は過去1年の安値圏（現在位置: {price_position:.1f}%）にあり、かつ配当利回り（{yield_val:.2f}%）が非常に魅力的な水準に達しています。底打ちからの上昇トレンド転換初動を示しており、絶好の長期仕込み場となる可能性があります。"
                status_append = f" 【底値圏・高利回り】株価は過去1年の安値圏にあり、配当利回りは {yield_val:.2f}% と極めて魅力的な水準にあります。"
                reasons.append(f"底値圏・高利回り({price_position:.1f}%, {yield_val:.2f}%)")
            else:
                position_label = "・底値圏"
                action_append = f"株価は過去1年の安値圏（現在位置: {price_position:.1f}%）にあります。75日線の上で推移し反転の兆しを見せており、下値リスクが限定的な長期的な仕込み時となる可能性があります。"
                status_append = f" 【底値圏】株価は過去1年の安値圏（最安値から {price_position:.1f}% の位置）にあり、底打ちからの上昇トレンド転換初動を示しています。"
                reasons.append(f"過去1年底値圏({price_position:.1f}%)")
        else:
            action_append = "上昇トレンドに沿った順張りの買い場。"
            status_append = f" 株価は過去1年のレンジの中位（現在位置: {price_position:.1f}%）で上昇トレンドを形成しています。"
            reasons.append(f"過去1年中値圏({price_position:.1f}%)")

    # 長期調整判定 (75日線 または 200日線)
    is_long_adjustment = False
    max_deviation = 0.0
    is_contrarian = False # 逆張りフラグ
    try:
        ma_75 = stock_data.get("ma75") or stock_data.get("moving_average_75")
        ma_75_threshold = get_config("buy_signal.thresholds.ma_75_diff_threshold", -10.0)
        ma_200 = stock_data.get("ma200")
        
        if price > 0:
            dev_75 = (price - ma_75) / ma_75 * 100 if ma_75 else 0
            dev_200 = (price - ma_200) / ma_200 * 100 if ma_200 else 0
            
            # 75日線の下にある場合は「逆張り」として扱う
            if ma_75 and price < ma_75:
                is_contrarian = True
                
            if dev_75 <= ma_75_threshold or dev_200 <= -15.0:
                is_long_adjustment = True
                max_deviation = min(dev_75, dev_200)
    except: pass

    # トレンド判定をラベルとアクションに反映
    if is_contrarian:
        # 逆張り（下落トレンド中）のラベル・アクション修正
        label = f"⚡ 逆張り{label}"
        recommended_action = "短期リバウンド狙い。トレンドは下向きのため、深追いは厳禁です。"
        current_status = f"【逆張り】{current_status} ただし、中長期トレンド（75日線）の下にあるため、リスクは高めです。"
        if price_position is not None:
            current_status += f" 過去1年レンジでの現在位置: {price_position:.1f}%。"
            reasons.append(f"現在位置({price_position:.1f}%)")
    else:
        # 順張り（上昇トレンド中）のラベル修正
        label = f"📈 {label}(順張り{position_label})"
        recommended_action = f"トレンド追随。{action_append}"
        current_status = f"{current_status}{status_append}"

    # ロジック統合: 優良株の長期調整はチャンス（Level 4 以外の緩やかな調整を拾う）
    if is_long_adjustment:
        long_config = get_config("buy_signal.display.long_adjustment", {})
        label += long_config.get("suffix", "＋長期調整中")
        recommended_action = "高リスク・自律反発狙い。底打ちを確認するまで慎重に。"
        current_status += " " + long_config.get("current_status_append", "")
        reasons.append(f"長期乖離過大({max_deviation:.1f}%)")

    icon = config["icon_diamond"] if is_diamond else config["icon"]
    # 逆張りの場合はアイコンに雷を追加
    if is_contrarian:
        icon = f"⚡{icon}"

    return {
        "level": level,
        "is_diamond": is_diamond,
        "is_contrarian": is_contrarian,
        "is_unreliable": not is_reliable,
        "icon": icon,
        "label": label,
        "recommended_action": recommended_action,
        "current_status": current_status,
        "reasons": reasons + level2_reasons,
        "is_long_adjustment": is_long_adjustment # UI互換性のために明示的に返す
    }

def calculate_material_exhaustion_signal(stock_data: Dict[str, Any], market_summary: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """
    材料出尽くし感による株価変動シグナルを判定する。
    1. 🚨 好材料出尽くし警戒 (Sell the Fact Risk): 高値圏での過熱 + 反落初動
    2. ✨ 悪材料出尽くし・アク抜け (Bad News Bottoming): 極限底値圏からの反転上昇
    """
    if stock_data.get("asset_type", "jp_stock") != "jp_stock":
        return None

    try:
        price_val = stock_data.get("price")
        if isinstance(price_val, str): price_val = price_val.replace(',', '')
        price = float(price_val or 0)
        if price <= 0: return None

        rsi = stock_data.get("rsi14")
        if isinstance(rsi, str): rsi = float(rsi) if rsi != "N/A" else None
        
        rci = stock_data.get("rci26")
        if isinstance(rci, str): rci = float(rci) if rci != "N/A" else None

        ma25 = stock_data.get("ma25") or stock_data.get("moving_average_25")
        ma75 = stock_data.get("ma75") or stock_data.get("moving_average_75")
        ma200 = stock_data.get("ma200") or stock_data.get("moving_average_200")

        # 前日比 (チェンジ)
        change_val = stock_data.get("change")
        if isinstance(change_val, str): change_val = change_val.replace(',', '').replace('+', '')
        change = float(change_val or 0)

        dev_25 = ((price - ma25) / ma25 * 100) if ma25 and ma25 > 0 else 0
        dev_75 = ((price - ma75) / ma75 * 100) if ma75 and ma75 > 0 else 0
        dev_200 = ((price - ma200) / ma200 * 100) if ma200 and ma200 > 0 else 0

        rsi_prev = stock_data.get("rsi14_prev")
        if isinstance(rsi_prev, str): rsi_prev = float(rsi_prev) if rsi_prev != "N/A" else None

        # 1. 🚨 好材料出尽くし警戒 (Sell the Fact Risk)
        # 高値圏(25日線+5%超 または 75日線+10%超) × RSI ≧ 65 × RCI ≧ +70 × (前日比マイナス または RSI下降)
        if (dev_25 >= 5.0 or dev_75 >= 10.0) and (rsi is not None and rsi >= 65.0) and (rci is not None and rci >= 70.0):
            if change < 0 or (rsi_prev is not None and rsi < rsi_prev):
                reasons = [
                    f"買われすぎ高値圏(25日線乖離:{dev_25:+.1f}%, RSI:{rsi:.1f})",
                    f"RCI高値圏({rci:+.1f})からの反落初動"
                ]
                return {
                    "type": "sell_the_fact",
                    "level": 2,
                    "icon": "🚨",
                    "label": "🚨 出尽くし警戒",
                    "recommended_action": "買われすぎ高値圏からの反落初動。好材料出尽くしによる利益確定売りに注意（高値掴み厳禁）。",
                    "current_status": f"【好材料出尽くし警戒】高値圏(RSI:{rsi:.1f}, 25日線乖離:{dev_25:+.1f}%)から反落に転じています。好決算発表後であっても利益確定売りに押されるリスクが高い状態です。",
                    "reasons": reasons
                }

        # 2. ✨ 悪材料出尽くし・アク抜け (Bad News Bottoming)
        # 極限売られすぎ(75日線-10%以下 または 200日線-15%以下) × RSI ≦ 30 × RCI ≦ -70 × (前日比プラス または RSI上昇)
        if (dev_75 <= -10.0 or dev_200 <= -15.0) and (rsi is not None and rsi <= 30.0) and (rci is not None and rci <= -70.0):
            if change > 0 or (rsi_prev is not None and rsi > rsi_prev):
                reasons = [
                    f"売られすぎ極限圏(75日線乖離:{dev_75:+.1f}%, RSI:{rsi:.1f})",
                    f"RCI底値圏({rci:+.1f})からの反転上昇"
                ]
                return {
                    "type": "bad_news_bottoming",
                    "level": 2,
                    "icon": "✨",
                    "label": "✨ アク抜け期待",
                    "recommended_action": "売られすぎ極限圏からの反転上昇を検知。悪材料出尽くし・アク抜けによる逆張り打診買い場。",
                    "current_status": f"【悪材料出尽くし・アク抜け】極限の売られすぎ圏(RSI:{rsi:.1f}, 75日線乖離:{dev_75:+.1f}%)から反転上昇を開始しました。業績懸念の一巡による買戻し(アク抜け)が期待できる立ち上がりです。",
                    "reasons": reasons
                }
    except Exception as e:
        logger.warning(f"Error calculating material exhaustion signal for {stock_data.get('code')}: {e}")

    return None

def reconcile_signals(buy_signal: Optional[dict], sell_signal: Optional[dict], exhaustion_signal: Optional[dict] = None) -> Any:
    """
    購入シグナル、売却シグナル、および材料出尽くしシグナルが同時に発生した場合の優先順位を調整し、
    ユーザーの混乱を避けるために適切な出力を一つまたは整合した組み合わせに絞り込む。
    """
    # 2引数で呼ばれた場合は後方互換で2要素タプルを返す
    return_two = exhaustion_signal is None

    if not buy_signal and not sell_signal and not exhaustion_signal:
        return (buy_signal, sell_signal) if return_two else (buy_signal, sell_signal, exhaustion_signal)

    # 1. 売却側が「落ちるナイフ (Lv4)」の場合
    if sell_signal and sell_signal.get("level") == 4:
        return (None, sell_signal) if return_two else (None, sell_signal, None)

    # 2. 材料出尽くしが「🚨 出尽くし警戒 (Sell the Fact)」の場合
    if exhaustion_signal and exhaustion_signal.get("type") == "sell_the_fact":
        return (None, sell_signal or exhaustion_signal) if return_two else (None, sell_signal or exhaustion_signal, exhaustion_signal)

    # 3. 材料出尽くしが「✨ アク抜け期待 (Bad News Bottoming)」の場合
    if exhaustion_signal and exhaustion_signal.get("type") == "bad_news_bottoming":
        return (exhaustion_signal, None) if return_two else (exhaustion_signal, None, exhaustion_signal)

    # 4. 既存の売却側が「ピークアウト (Lv2)」または「過熱気味 (Lv1)」の場合
    if sell_signal and sell_signal.get("level") in [1, 2]:
        return (None, sell_signal) if return_two else (None, sell_signal, exhaustion_signal)

    # 5. 売却側が「長期調整 (Lv3: 75日線割れ)」の場合
    if sell_signal and sell_signal.get("level") == 3:
        return (buy_signal, None) if return_two else (buy_signal, None, exhaustion_signal)

    return (buy_signal, sell_signal) if return_two else (buy_signal, sell_signal, exhaustion_signal)

def _enrich_stock_data(merged_data: Dict[str, Any], scraped_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    銘柄データに分析（スコア、シグナル）を付与し、必要に応じてDBを更新する。
    """
    if "error" in merged_data:
        return merged_data

    code = merged_data.get('code')
    asset_type = merged_data.get('asset_type', 'jp_stock')

    # 1. 分析の実行 (国内株式のみ)
    if asset_type == 'jp_stock':
        # --- [自己修復 & 仮想挿入ロジック] 時系列データの完全補完 ---
        # 以前に取得済みのデータやキャッシュに対して、最新価格とDB履歴を組み合わせてMAを再計算する
        # これにより、通信なしでGC/DCを正確に検知可能にする
        try:
            # 常に最新の履歴から再計算を試みる (ロジック変更に追従するため)
            histories_db = history_manager.get_historical_data_for_analysis(code)
            if histories_db:
                price_val = merged_data.get("price")
                if isinstance(price_val, str): price_val = price_val.replace(',', '')
                current_price = float(price_val or 0)
                
                if current_price > 0:
                    # DBの先頭が今日の日付なら、それを除いたものが「過去履歴」
                    today_str = history_manager.get_now_jst().strftime("%Y-%m-%d")
                    if histories_db[0]["date"] == today_str:
                        history_prices = [h["closePrice"] for h in histories_db[1:] if h.get("closePrice") is not None]
                    else:
                        history_prices = [h["closePrice"] for h in histories_db if h.get("closePrice") is not None]
                    
                    # 仮想挿入リスト: [当日, 前日, 前々日, ...]
                    combined = [current_price] + history_prices
                    
                    def calc_ma(prices, days):
                        if len(prices) < days: return None
                        return sum(prices[:days]) / days
                    
                    # 当日および前日のMAを再計算して上書き
                    merged_data["moving_average_25"] = calc_ma(combined, 25)
                    merged_data["moving_average_75"] = calc_ma(combined, 75)
                    merged_data["moving_average_200"] = calc_ma(combined, 200)
                    
                    merged_data["moving_average_25_prev"] = calc_ma(history_prices, 25)
                    merged_data["moving_average_75_prev"] = calc_ma(history_prices, 75)
                    merged_data["moving_average_200_prev"] = calc_ma(history_prices, 200)
                    
                    # 互換用キー
                    merged_data["ma25"] = merged_data["moving_average_25"]
                    merged_data["ma75"] = merged_data["moving_average_75"]
                    merged_data["ma200"] = merged_data["moving_average_200"]
                    
                    # logger.debug(f"Computed virtual MAs for {code}: 25={merged_data['ma25']}, prev={merged_data['moving_average_25_prev']}")
        except Exception as e:
            logger.warning(f"Failed to virtual-calculate MAs for {code}: {e}")

        # --- 株式分割適用済み銘柄の配当自己修復 (Self-Healing Dividend Correction) (#330) ---
        try:
            applied_splits = {s["code"]: float(s["ratio"]) for s in history_manager.get_applied_split_alerts()}
            if code in applied_splits:
                ratio = applied_splits[code]
                cur_dps = float(merged_data.get("annual_dividend") or 0)
                div_hist = merged_data.get("dividend_history", {})
                if cur_dps > 0 and div_hist and ratio > 1.0:
                    cur_y = datetime.now().year
                    future_years = [str(cur_y), str(cur_y + 1), str(cur_y + 2)]
                    future_candidates = {y: float(v) for y, v in div_hist.items() if y in future_years and float(v) > 0}
                    if future_candidates:
                        latest_future_val = future_candidates[max(future_candidates.keys())]
                        # 乖離比率が概ね分割比率相当(0.8〜1.2*ratio)の場合、分割前の旧DPSと判定して自己修復
                        if 0.8 * ratio <= (cur_dps / latest_future_val) <= 1.2 * ratio:
                            logger.info(f"Self-Healing Split Dividend Correction for {code}: dps {cur_dps} -> {latest_future_val} (ratio={ratio})")
                            merged_data["annual_dividend"] = latest_future_val
                            p_val = float(str(merged_data.get("price") or 0).replace(',', ''))
                            if p_val > 0:
                                merged_data["yield"] = f"{(latest_future_val / p_val) * 100:.2f}"
                                merged_data["dividend_yield"] = float(merged_data["yield"])
        except Exception as split_e:
            logger.warning(f"Failed to check split dividend self-healing for {code}: {split_e}")

        merged_data["consecutive_increase_years"] = calculate_consecutive_dividend_increase(merged_data.get("dividend_history", {}))
        score, details = calculate_score(merged_data)
        merged_data["score"] = score
        merged_data["score_details"] = details

        # ダイヤモンド（優良銘柄）判定を独立して保持
        f_score = details.get("per", 0) + details.get("pbr", 0) + details.get("roe", 0) + \
                  details.get("yield", 0) + details.get("consecutive_increase", 0) + \
                  details.get("payout_ratio", 0)
        f_diamond = get_config("buy_signal.thresholds.fundamental_diamond", 4)
        merged_data["is_diamond"] = f_score >= f_diamond

        # DOEの算出 (予想DOE = 予想年間配当金 / BPS * 100)
        try:
            bps_raw = merged_data.get("bps", "N/A")
            annual_div = float(merged_data.get("annual_dividend", 0))
            if bps_raw not in [None, "N/A", "--", ""]:
                bps_val = float(str(bps_raw).replace(',', ''))
                if bps_val > 0 and annual_div >= 0:
                    merged_data["doe"] = round((annual_div / bps_val) * 100, 2)
                else:
                    merged_data["doe"] = "N/A"
            else:
                merged_data["doe"] = "N/A"
        except Exception as e:
            merged_data["doe"] = "N/A"

        # 為替感受性の判定 (輸出感応高 🚗 / 内需型 🛡️)
        merged_data["fx_sensitivity"] = _categorize_industry_fx_sensitivity(merged_data.get("industry", ""))

        # シグナルの判定
        raw_sell = calculate_sell_signal(merged_data)
        merged_data["raw_sell_signal"] = raw_sell

        # 75日線割れ (長期調整) フラグの付与
        price_val_chk = merged_data.get("price")
        ma75_val_chk = merged_data.get("moving_average_75") or merged_data.get("ma75")
        try:
            p_chk = float(str(price_val_chk).replace(',', '')) if price_val_chk is not None else 0.0
            ma75_chk = float(ma75_val_chk) if ma75_val_chk is not None else 0.0
            merged_data["is_long_term_discount"] = (p_chk > 0 and ma75_chk > 0 and p_chk < ma75_chk)
        except (ValueError, TypeError):
            merged_data["is_long_term_discount"] = False

        merged_data["buy_signal"] = calculate_buy_signal(merged_data)
        merged_data["sell_signal"] = raw_sell
        merged_data["exhaustion_signal"] = calculate_material_exhaustion_signal(merged_data)

        # 重複・相反シグナルの抑制 (モック等の2要素/3要素返却に安全対応)
        rec_res = reconcile_signals(
            merged_data.get("buy_signal"), merged_data.get("sell_signal"), merged_data.get("exhaustion_signal")
        )
        if isinstance(rec_res, (list, tuple)) and len(rec_res) == 3:
            merged_data["buy_signal"], merged_data["sell_signal"], merged_data["exhaustion_signal"] = rec_res
        else:
            merged_data["buy_signal"], merged_data["sell_signal"] = rec_res[0], rec_res[1]

        # 簡易的な価格乖離検知 (株式分割の疑い)
        price_val = merged_data.get("price")
        if isinstance(price_val, str): price_val = price_val.replace(',', '')
        try:
            current_price = float(price_val or 0)
            if current_price > 0:
                last_db_price = history_manager.get_latest_price_from_db(code)
                if last_db_price and last_db_price > 0:
                    ratio = last_db_price / current_price
                    # 30%以上の乖離（1:1.45以上の分割、または逆の併合）を検知
                    if ratio >= 1.45 or ratio <= 0.7:
                        # すでに確定アラートがない場合、即座にDBへアラートを自動保存（永続化）
                        if not history_manager.has_pending_split_alert(code):
                            rounded_ratio = history_manager.round_split_ratio(ratio)
                            merged_data["potential_split"] = True
                            merged_data["potential_split_ratio"] = rounded_ratio
                            try:
                                history_manager.add_split_alert(code, rounded_ratio)
                                logger.info(f"Auto-persisted split alert for {code} with ratio {rounded_ratio}")
                            except Exception as alert_e:
                                logger.error(f"Failed to auto-persist split alert for {code}: {alert_e}")
        except Exception as e:
            logger.warning(f"Error checking potential split for {code}: {e}")

    elif asset_type == 'us_stock':
        # 米国株の配当性向：すでに取得済みの場合はそれを優先、なければ予想配当利回り * 予想PERで算出
        payout_raw = merged_data.get("payout_ratio", "N/A")
        if payout_raw in [None, "N/A", "--", ""]:
            try:
                yield_raw = merged_data.get("yield", "N/A")
                per_raw = merged_data.get("per", "N/A")
                if yield_raw not in [None, "N/A", "--", ""] and per_raw not in [None, "N/A", "--", ""]:
                    y_val = float(str(yield_raw).replace('%', '').replace(',', ''))
                    p_val = float(str(per_raw).replace(',', ''))
                    if y_val >= 0 and p_val > 0:
                        # 配当利回り * PER = 配当性向
                        merged_data["payout_ratio"] = round(y_val * p_val, 2)
                    else:
                        merged_data["payout_ratio"] = "N/A"
                else:
                    merged_data["payout_ratio"] = "N/A"
            except Exception as e:
                merged_data["payout_ratio"] = "N/A"

    # 2. スナップショットの保存 (DB更新) - 全アセットタイプ対象
    # キャッシュヒット時であっても、ロジック変更等で分析結果が変わった場合は保存する
    save_target = scraped_data if scraped_data else merged_data
    if save_target and "error" not in save_target:
        try:
            # 修正: history_manager.get_daily_data によって merged_data 側は補完されている可能性がある
            # save_target (DBレコード実体) が不完全な場合、補完済みの merged_data から属性を引き継いで
            # DB側のレコードも「完全な状態」へ修復（上書き）させる
            if not save_target.get("name") and merged_data.get("name"):
                for key in ["name", "per", "pbr", "roe", "yield", "eps", "settlement_month", "industry", "asset_type", "market", "bps", "payout_ratio", "doe", "payout_ratio_history"]:
                    if key in merged_data and key not in save_target:
                        save_target[key] = merged_data[key]

            # 変更検知用のフラグ
            is_changed = False
            
            # A. 分析スナップショット (国内株のみ)
            if asset_type == 'jp_stock':
                new_analysis = {
                    "total_score": merged_data.get("score"),
                    "score_details": merged_data.get("score_details"),
                    "buy_signal": merged_data.get("buy_signal"),
                    "sell_signal": merged_data.get("sell_signal"),
                    "is_reliable": merged_data.get("score_details", {}).get("is_reliable", True)
                }
                # 既存データと比較 (なければ新規保存)
                if save_target.get("analysis_snapshot") != new_analysis:
                    save_target["analysis_snapshot"] = new_analysis
                    is_changed = True

            # B. 保有情報スナップショット (全アセット共通)
            # portfolio.json から読み込まれた保有情報のリスト（買付単価、数量、メモ等）を保存
            holdings = merged_data.get("holdings", [])
            if holdings:
                # 既存データと比較
                if save_target.get("holdings_snapshot") != holdings:
                    save_target["holdings_snapshot"] = holdings
                    is_changed = True
            
            # DB保存実行 (新規取得時、または内容に変更があった場合のみ)
            # ※新しくスクレイピングされたデータには _db_updated_at_jst がまだない
            is_newly_scraped = "_db_updated_at_jst" not in save_target
            
            if is_newly_scraped or is_changed:
                history_manager.save_daily_data(
                    code, 
                    asset_type, 
                    save_target
                )
                if is_changed and not is_newly_scraped:
                    logger.info(f"Updated analysis snapshot for {code} in DB (logic/holding change)")
        except Exception as e:
            logger.error(f"Failed to save snapshot for {code}: {e}")

    return merged_data

# --- 計算ヘルパー関数 ---

def calculate_consecutive_dividend_increase(dividend_history: dict) -> int:
    if not dividend_history or len(dividend_history) < 2: return 0
    sorted_years = sorted(dividend_history.keys(), reverse=True)
    consecutive_years = 0
    for i in range(len(sorted_years) - 1):
        current_year_str, previous_year_str = sorted_years[i], sorted_years[i+1]
        try:
            current_dividend = float(dividend_history[current_year_str])
            previous_dividend = float(dividend_history[previous_year_str])
        except (ValueError, TypeError): break
        if current_dividend <= previous_dividend: break
        consecutive_years += 1
    return consecutive_years

def calculate_score(stock_data: dict) -> tuple[int, dict]:
    details = {
        "per": 0, "pbr": 0, "roe": 0, "yield": 0, "consecutive_increase": 0,
        "payout_ratio": 0,
        "trend_short": 0, "trend_medium": 0, "trend_long": 0, "trend_signal": 0,
        "gc_25_75": 0, "gc_75_200": 0,
        "fibonacci": 0, "rci": 0, "range_yearly": 0,
        "is_fib_convergence": False
    }
    missing_items = []
    is_calculable = False

    # (中略: ファンダメンタルズ評価は変更なし)
    
    # --- 既存のファンダメンタルズ評価 ---
    try:
        per_raw = stock_data.get("per", "N/A")
        if per_raw in [None, "N/A", "--", ""]:
            missing_items.append("PER")
            per = float("inf")
        else:
            per = float(str(per_raw).replace('倍', '').replace(',', ''))
            is_calculable = True
            if per <= get_config("per.undervalued", 15.0): details["per"] += 1
            if per <= 10.0: details["per"] += 1
    except (ValueError, TypeError): 
        missing_items.append("PER")

    try:
        pbr_raw = stock_data.get("pbr", "N/A")
        if pbr_raw in [None, "N/A", "--", ""]:
            missing_items.append("PBR")
            pbr = float("inf")
        else:
            pbr = float(str(pbr_raw).replace('倍', '').replace(',', ''))
            is_calculable = True
            if pbr <= get_config("pbr.undervalued", 1.0): details["pbr"] += 1
            if pbr <= 0.7: details["pbr"] += 1
    except (ValueError, TypeError):
        missing_items.append("PBR")

    try:
        roe_raw = stock_data.get("roe", "N/A")
        if roe_raw in [None, "N/A", "--", ""]:
            missing_items.append("ROE")
            roe = 0.0
        else:
            roe = float(str(roe_raw).replace('%', '').replace(',', ''))
            is_calculable = True
            if roe >= get_config("roe.undervalued", 10.0): details["roe"] += 1
            if roe >= 15.0: details["roe"] += 1
    except (ValueError, TypeError):
        missing_items.append("ROE")

    try:
        yield_raw = stock_data.get("yield", "N/A")
        if yield_raw in [None, "N/A", "--", ""]:
            missing_items.append("配当利回り")
            yield_val = 0.0
        else:
            yield_val = float(str(yield_raw).replace('%', '').replace(',', ''))
            is_calculable = True
            if yield_val >= get_config("yield.undervalued", 3.0): details["yield"] += 1
            if yield_val >= 4.0: details["yield"] += 1
    except (ValueError, TypeError):
        missing_items.append("配当利回り")

    try:
        increase_years = int(stock_data.get("consecutive_increase_years", 0))
        is_calculable = True
        if increase_years >= get_config("consecutive_increase.good", 3): details["consecutive_increase"] += 1
        if increase_years >= get_config("consecutive_increase.excellent", 7): details["consecutive_increase"] += 1
    except (ValueError, TypeError): pass

    try:
        payout_raw = stock_data.get("payout_ratio", "N/A")
        if payout_raw in [None, "N/A", "--", ""]:
            missing_items.append("配当性向")
        else:
            payout_val = float(str(payout_raw).replace('%', '').replace(',', ''))
            is_calculable = True
            payout_min = get_config("payout_ratio.score_min", 20.0)
            payout_max = get_config("payout_ratio.score_max", 60.0)
            if payout_min <= payout_val <= payout_max:
                details["payout_ratio"] = 1
    except (ValueError, TypeError):
        missing_items.append("配当性向")

    # --- トレンド評価 ---
    if get_config("trend.enabled", False):
        try:
            price_val = stock_data.get("price")
            if isinstance(price_val, str):
                price_val = price_val.replace(',', '')
            price = float(price_val or 0)
            ma_25 = stock_data.get("ma25") or stock_data.get("moving_average_25")
            ma_75 = stock_data.get("ma75") or stock_data.get("moving_average_75")
            ma_200 = stock_data.get("ma200") or stock_data.get("moving_average_200")

            if price > 0:
                if ma_25 and price > ma_25:
                    is_calculable = True
                    details["trend_short"] += 1
                if ma_75 and price > ma_75:
                    is_calculable = True
                    details["trend_medium"] += 1
                if ma_200 and price > ma_200:
                    is_calculable = True
                    details["trend_long"] += 1
                if ma_25 and ma_75 and ma_25 > ma_75:
                    is_calculable = True
                    details["trend_signal"] += 1

                # --- ゴールデンクロス(GC)判定 ---
                ma_25_prev = stock_data.get("moving_average_25_prev")
                ma_75_prev = stock_data.get("moving_average_75_prev")
                ma_200_prev = stock_data.get("moving_average_200_prev")

                # 中期GC (25日 / 75日)
                if ma_25 and ma_75 and ma_25_prev and ma_75_prev:
                    if ma_25_prev <= ma_75_prev and ma_25 > ma_75:
                        details["gc_25_75"] = 1
                        is_calculable = True

                # 長期GC (75日 / 200日)
                if ma_75 and ma_200 and ma_75_prev and ma_200_prev:
                    if ma_75_prev <= ma_200_prev and ma_75 > ma_200:
                        details["gc_75_200"] = 1
                        is_calculable = True

            # --- フィボナッチ判定 (短期・長期統合) ---
            fib_keys_short = ["fibonacci_3m", "fibonacci_6m"]
            fib_key_long = "fibonacci_1y"
            
            fib_short_hit = None
            fib_long_hit = None
            min_ret = get_config("trend.fibonacci.min_retracement", 50.0)
            max_ret = get_config("trend.fibonacci.max_retracement", 78.6)
            
            # 短期（3m, 6m）の判定
            for k in fib_keys_short:
                f = stock_data.get(k)
                if f and isinstance(f, dict):
                    ret = f.get("retracement")
                    if ret is not None and min_ret <= ret <= max_ret:
                        fib_short_hit = f
                        break # 短い期間を優先

            # 長期（1y）の判定
            f_long = stock_data.get(fib_key_long) or stock_data.get("fibonacci")
            if f_long and isinstance(f_long, dict):
                ret = f_long.get("retracement")
                if ret is not None and min_ret <= ret <= max_ret:
                    fib_long_hit = f_long
            
            # スコアリング（いずれかヒットで1点、インフレ防止のため1点のまま維持）
            if fib_short_hit or fib_long_hit:
                details["fibonacci"] = 1
                is_calculable = True
            
            # コンバージェンス（Wフィボ）判定
            if fib_short_hit and fib_long_hit:
                details["is_fib_convergence"] = True
            
            # 表示用データのセット（短い方を優先）
            fib_hit = fib_short_hit or fib_long_hit
            if fib_hit:
                stock_data["fibonacci"] = fib_hit
            
            # 年間安値圏判定 (下位25%以内) は引き続き1年ベースで判定
            fib_1y_val = stock_data.get("fibonacci_1y") or stock_data.get("fibonacci")
            if fib_1y_val and isinstance(fib_1y_val, dict):
                ret_1y = fib_1y_val.get("retracement")
                if ret_1y is not None and ret_1y >= 75.0:
                    is_calculable = True
                    details["range_yearly"] += 1
            
            if not fib_short_hit and not fib_long_hit and get_config("trend.fibonacci.enabled", True) and "フィボナッチ" not in missing_items:
                if not stock_data.get("fibonacci"):
                    missing_items.append("フィボナッチ")

            # --- RCI判定 ---
            rci_val = stock_data.get("rci_26")
            if rci_val is not None:
                threshold = get_config("trend.rci.threshold", -80)
                if rci_val <= threshold:
                    is_calculable = True
                    details["rci"] += 1
            elif get_config("trend.rci.enabled", True):
                missing_items.append("RCI")

        except (ValueError, TypeError): pass

    # 重要項目 (PER, PBR, 利回り) のいずれかが欠損している場合は信頼性が低いとみなす
    important_missing = [item for item in ["PER", "PBR", "配当利回り"] if item in missing_items]
    is_reliable = len(important_missing) == 0

    total_score = sum(details.values())
    details["missing_items"] = missing_items
    details["is_reliable"] = is_reliable
    
    return total_score if is_calculable else -1, details

def get_cache_threshold_time(asset_type: str, now_jst: datetime, market_times: dict) -> datetime:
    """
    指定されたアセットタイプの、キャッシュが有効であるための「最新の基準時刻」を算出する。
    「直近の市場開始」と「直近の市場終了」の遅い方を返す。
    """
    config = market_times.get(asset_type, market_times.get("jp_stock", {}))

    def get_last_time(h_m_str, is_open_time=False):
        hour, minute = map(int, h_m_str.split(":"))
        t = now_jst.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if now_jst < t:
            t -= timedelta(days=1)

        # 市場ごとの休場判定
        if asset_type in ['jp_stock', 'investment_trust']:
            # 日本市場（祝日・年末年始を考慮）
            while is_jp_market_holiday(t):
                t -= timedelta(days=1)
        elif asset_type in ['us_stock', 'market_index']:
            # 米国株/指標（現状は土日ベース、将来的に米国祝日対応も検討可能）
            if is_open_time:
                # 開始が発生しないのは 土(5) と 日(6)
                while t.weekday() >= 5:
                    t -= timedelta(days=1)
            else:
                # 終了が発生しないのは 日(6) と 月(0) (時差考慮)
                while t.weekday() in [0, 6]:
                    t -= timedelta(days=1)
        else:
            # デフォルト（土日）
            while t.weekday() >= 5:
                t -= timedelta(days=1)
        return t

    last_open = get_last_time(config.get("open_time_jst", "09:00"), True)
    last_close = get_last_time(config.get("close_time_jst", "15:30"), False)

    return max(last_open, last_close)
async def _fetch_scraped_data_with_cache(code: str, asset_type: str, scraper_instance: Any, db_cache: Optional[dict] = None) -> Dict[str, Any]:
    """
    スマートキャッシュロジックを適用して単一の銘柄データを取得する。
    1. メモリキャッシュ 2. DBキャッシュ 3. スクレイピング の順で試行。
    """
    now_jst = history_manager.get_now_jst()
    market_times = get_config("system.market_times", {})

    # 1. メモリキャッシュ確認
    if scraper_instance.is_cached(code):
        return await asyncio.to_thread(scraper_instance.fetch_data, code)

    # 2. DBキャッシュ確認
    db_data = db_cache or history_manager.get_daily_data(code)
    if db_data:
        threshold_time = get_cache_threshold_time(asset_type, now_jst, market_times)
        updated_at_str = db_data.get("_db_updated_at_jst")

        is_fresh = False
        if updated_at_str:
            try:
                updated_at = datetime.fromisoformat(updated_at_str).replace(tzinfo=history_manager.JST)
                # 判定: DBの更新時刻が「最新の市場イベント」以降であれば「最新」
                # または、更新から1時間以内であれば「最新」
                if updated_at >= threshold_time or (now_jst - updated_at).total_seconds() < 3600:
                    is_fresh = True
            except ValueError: pass

        if is_fresh:
            # スクレイパーのメモリキャッシュにも同期
            scraper_instance.cache[code] = db_data
            return db_data

    # 3. スクレイピング実行
    result = await asyncio.to_thread(scraper_instance.fetch_data, code)

    # 成功データをDBに永続化
    if result and "error" not in result:
        history_manager.save_daily_data(code, asset_type, result)

    return result


class BackgroundSyncManager:
    _instance = None
    _lock = None

    def __init__(self):
        self.is_syncing = False
        self.status = "idle"  # idle, syncing, completed, circuit_broken, error
        self.total_count = 0
        self.completed_count = 0
        self.current_code = ""
        self.current_name = ""
        self.last_completed_at = None
        self.oldest_data_at = None
        self.error_message = None

    @classmethod
    def get_instance(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def to_dict(self):
        return {
            "is_syncing": self.is_syncing,
            "status": self.status,
            "total_count": self.total_count,
            "completed_count": self.completed_count,
            "current_code": self.current_code,
            "current_name": self.current_name,
            "last_completed_at": self.last_completed_at,
            "oldest_data_at": self.oldest_data_at,
            "error_message": self.error_message,
        }

    async def start_sync_if_needed(self, stale_items, total_portfolio_count):
        if self._lock is None:
            self._lock = asyncio.Lock()

        async with self._lock:
            if self.is_syncing:
                return  # すでに実行中

            if not stale_items:
                return

            self.is_syncing = True
            self.status = "syncing"
            self.total_count = len(stale_items)
            self.completed_count = 0
            self.error_message = None

            asyncio.create_task(self._run_sync(stale_items))

    async def _run_sync(self, stale_items):
        concurrency_limit = get_config("system.scraping.concurrency_limit", 1)
        delay_min = get_config("system.scraping.delay_min", 1.5)
        delay_max = get_config("system.scraping.delay_max", 4.0)
        failure_threshold = get_config("system.scraping.failure_threshold", 3)

        consecutive_failures = 0

        for item in stale_items:
            code = item.get("code")
            asset_type = item.get("asset_type", "jp_stock")
            name = item.get("name", code)

            self.current_code = code
            self.current_name = name

            try:
                scraper_obj = scraper.get_scraper(asset_type)
                wait_time = random.uniform(delay_min, delay_max)
                await asyncio.sleep(wait_time)

                result = await asyncio.to_thread(scraper_obj.fetch_data, code)

                if result and "error" not in result:
                    history_manager.save_daily_data(code, asset_type, result)
                    consecutive_failures = 0
                else:
                    consecutive_failures += 1
                    status_code = result.get("error_details", {}).get("status_code") if result else None
                    if status_code == 403 or consecutive_failures >= failure_threshold:
                        logger.error(f"Background Sync: サーキットブレーカー発動 ({code})")
                        self.status = "circuit_broken"
                        self.error_message = f"403 Forbidden / アクセス制限を検知したため安全停止しました ({code})"
                        self.is_syncing = False
                        return
            except Exception as e:
                logger.error(f"Background Sync Error for {code}: {e}")
                consecutive_failures += 1

            self.completed_count += 1

        self.is_syncing = False
        self.status = "completed"
        self.last_completed_at = datetime.now(history_manager.JST).isoformat()
        self.current_code = ""
        self.current_name = ""


sync_manager = BackgroundSyncManager.get_instance()


async def is_client_disconnected(request: Optional[Any]) -> bool:
    if not request:
        return False
    try:
        if asyncio.iscoroutinefunction(request.is_disconnected):
            return await request.is_disconnected()
        res = request.is_disconnected()
        if asyncio.iscoroutine(res) or hasattr(res, '__await__'):
            return await res
        return bool(res)
    except Exception:
        return False


def evaluate_market_volatility(idx_item: Dict[str, Any], vol_config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    市場指標または為替データの前日比から急変動ステータスを判定し、
    is_volatile, volatility_direction, volatility_label を付与して返す（Issue #349）。
    """
    if vol_config is None:
        vol_config = get_config("market_volatility_monitoring", {}) or {}
    if not isinstance(vol_config, dict):
        vol_config = {}

    enabled = bool(vol_config.get("enabled", True))
    if not enabled:
        idx_item["is_volatile"] = False
        idx_item["volatility_direction"] = None
        idx_item["volatility_label"] = None
        return idx_item

    try:
        idx_thresh = float(vol_config.get("index_change_percent_threshold", 1.5))
    except (ValueError, TypeError):
        idx_thresh = 1.5
    try:
        fx_yen_thresh = float(vol_config.get("fx_change_yen_threshold", 1.0))
    except (ValueError, TypeError):
        fx_yen_thresh = 1.0
    try:
        fx_pct_thresh = float(vol_config.get("fx_change_percent_threshold", 0.7))
    except (ValueError, TypeError):
        fx_pct_thresh = 0.7

    def _parse_float(val: Any) -> Optional[float]:
        if val is None or val == "" or val == "N/A" or val == "---":
            return None
        if isinstance(val, (int, float)):
            return float(val)
        try:
            s = str(val).replace(",", "").replace("%", "").replace("+", "").replace("円", "").strip()
            return float(s) if s else None
        except (ValueError, TypeError):
            return None

    chg_val = _parse_float(idx_item.get("change"))
    pct_val = _parse_float(idx_item.get("change_percent"))
    is_fx = bool(idx_item.get("is_fx")) or idx_item.get("code") == "USDJPY=X" or "ドル円" in str(idx_item.get("name", ""))

    is_volatile = False
    direction = None
    label = None

    if is_fx:
        cond_yen = chg_val is not None and abs(chg_val) >= fx_yen_thresh
        cond_pct = pct_val is not None and abs(pct_val) >= fx_pct_thresh
        if cond_yen or cond_pct:
            is_volatile = True
            ref_val = chg_val if chg_val is not None and chg_val != 0 else (pct_val or 0.0)
            if ref_val >= 0:
                direction = "up"
                label = "⚡ 円安急進"
            else:
                direction = "down"
                label = "⚡ 円高急進"
    else:
        if pct_val is not None and abs(pct_val) >= idx_thresh:
            is_volatile = True
            if pct_val >= 0:
                direction = "up"
                label = "⚡ 急騰"
            else:
                direction = "down"
                label = "⚡ 急落"

    idx_item["is_volatile"] = is_volatile
    idx_item["volatility_direction"] = direction
    idx_item["volatility_label"] = label
    return idx_item


async def _get_processed_asset_data(request: Optional[Any] = None, force: bool = False) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    ポートフォリオ内の全資産のデータを並行して取得し、スコア計算などを行う。
    JST基準の市場確定時刻に基づき、DBキャッシュをインテリジェントに活用する。
    戻り値: (処理済みデータリスト, 統計メタデータ)
    """
    try:
        portfolio = portfolio_manager.load_portfolio()
    except json.JSONDecodeError as e:
        logger.error(f"portfolio.json JSON Decode Error: {e}")
        raise HTTPException(
            status_code=500,
            detail=f"portfolio.json の形式が不正です。カンマの有無や括弧の対応を確認してください。<br>エラー詳細: {str(e)}<br>ヒント: <a href='https://jsonlint.com/' target='_blank'>JSON Lint</a> などで構文チェックを行ってください。"
        )

    if not portfolio: return []

    start_time = time.perf_counter()
    now_jst = history_manager.get_now_jst()

    # 全銘柄の最新DBキャッシュを一括取得 (日付不問)
    db_cache_map = history_manager.get_latest_daily_data_all()

    # 保留中の株式分割アラートを一括取得してマップ化 (新規)
    try:
        split_alerts_map = {alert["code"]: alert for alert in history_manager.get_pending_split_alerts()}
    except Exception as e:
        logger.error(f"Failed to load pending split alerts: {e}")
        split_alerts_map = {}

    # スクレイピング設定の取得
    concurrency_limit = get_config("system.scraping.concurrency_limit", 1)
    delay_min = get_config("system.scraping.delay_min", 1.5)
    delay_max = get_config("system.scraping.delay_max", 4.0)
    failure_threshold = get_config("system.scraping.failure_threshold", 3)

    # 市場時刻設定の取得
    market_times = get_config("system.market_times", {})

    # 同時実行数を制限するセマフォ
    semaphore = asyncio.Semaphore(concurrency_limit)
    import random

    # サーキットブレーカーの状態管理
    is_circuit_open = False
    consecutive_failures = 0
    lock = asyncio.Lock() # 共有変数の保護用

    # キャンセル共有フラグ
    is_cancelled_by_client = False

    async def fetch_with_smart_cache_bulk(scraper_instance, code, asset_type):
        nonlocal is_circuit_open, consecutive_failures, is_cancelled_by_client

        # 1. データの特定 (メモリ または DB)
        cached_data = None
        is_fresh = False
        source = None

        if is_cancelled_by_client or await is_client_disconnected(request):
            is_cancelled_by_client = True
            return {"code": code, "error": "Cancelled by user"}

        if force:
            # 強制更新時はメモリキャッシュを破棄
            scraper_instance.cache.pop(code, None)
        else:
            # 1a. メモリキャッシュ確認
            if scraper_instance.is_cached(code):
                mem_data = await asyncio.to_thread(scraper_instance.fetch_data, code)
                if mem_data:
                    mem_data = mem_data.copy()
                    # キーが欠損している場合はデフォルト値で自己修復(補完)し、キャッシュを有効とする
                    if asset_type == 'jp_stock':
                        if "bps" not in mem_data:
                            mem_data["bps"] = "N/A"
                        if "payout_ratio" not in mem_data:
                            mem_data["payout_ratio"] = "N/A"
                            mem_data["payout_ratio_history"] = []
                    elif asset_type == 'us_stock':
                        if "payout_ratio" not in mem_data:
                            mem_data["payout_ratio"] = "N/A"
                            mem_data["payout_ratio_history"] = []

                    cached_data = mem_data
                    # メモリキャッシュオブジェクト自身も更新データに差し替え
                    scraper_instance.cache[code] = mem_data
                    source = "Memory"
                    is_fresh = True

            # 1b. DBキャッシュ確認 (メモリにない場合)
            if not cached_data:
                db_data = db_cache_map.get(code)
                if db_data:
                    db_data = db_data.copy()
                    # キーが欠損している場合はデフォルト値で自己修復(補完)し、キャッシュを有効とする
                    if asset_type == 'jp_stock':
                        if "bps" not in db_data:
                            db_data["bps"] = "N/A"
                        if "payout_ratio" not in db_data:
                            db_data["payout_ratio"] = "N/A"
                            db_data["payout_ratio_history"] = []
                    elif asset_type == 'us_stock':
                        if "payout_ratio" not in db_data:
                            db_data["payout_ratio"] = "N/A"
                            db_data["payout_ratio_history"] = []

                    threshold_time = get_cache_threshold_time(asset_type, now_jst, market_times)
                    if asset_type == 'market_index':
                        # 市場指標（日経平均・TOPIX・先物・為替）のスマートキャッシュ判定 (#390)
                        updated_at_str = db_data.get("_db_updated_at_jst")
                        if updated_at_str:
                            try:
                                updated_at = datetime.fromisoformat(updated_at_str)
                                if updated_at.tzinfo is None:
                                    updated_at = updated_at.replace(tzinfo=history_manager.JST)
                                else:
                                    updated_at = updated_at.astimezone(history_manager.JST)

                                idx_cache_ttl = int(get_config("system.market_indices_cache_ttl_seconds", get_config("market_indices_cache_ttl_seconds", 900)))
                                age_seconds = (now_jst - updated_at).total_seconds()

                                # 先物・為替（平日ほぼ24時間取引）
                                is_24h_trading = (code == "USDJPY=X" or "USD" in code or code == "5040469.O" or "先物" in str(db_data.get("name", "")))
                                if is_24h_trading:
                                    # 週末休場（土曜朝06:00〜月曜朝06:00 JST）判定
                                    is_weekend_closed = (now_jst.weekday() == 5 and now_jst.time() >= datetime.strptime("06:00", "%H:%M").time()) or \
                                                        (now_jst.weekday() == 6) or \
                                                        (now_jst.weekday() == 0 and now_jst.time() < datetime.strptime("06:00", "%H:%M").time())
                                    if is_weekend_closed:
                                        if updated_at >= threshold_time:
                                            cached_data = db_data
                                            source = "DB"
                                            is_fresh = True
                                    else:
                                        if age_seconds < idx_cache_ttl:
                                            cached_data = db_data
                                            source = "DB"
                                            is_fresh = True
                                else:
                                    # 国内現物指数 (日経平均 998407.O, TOPIX 998405.T 等)
                                    is_holiday = is_jp_market_holiday(now_jst)
                                    is_market_hours = (not is_holiday) and (datetime.strptime("09:00", "%H:%M").time() <= now_jst.time() < datetime.strptime("15:30", "%H:%M").time())
                                    if is_market_hours:
                                        # 日中市場開催中は設定されたTTL（15分）以内のキャッシュのみ有効
                                        if age_seconds < idx_cache_ttl:
                                            cached_data = db_data
                                            source = "DB"
                                            is_fresh = True
                                    else:
                                        # 市場時間外は大引け確定キャッシュ（直近クローズ以降）があれば有効
                                        if updated_at >= threshold_time:
                                            cached_data = db_data
                                            source = "DB"
                                            is_fresh = True
                            except ValueError:
                                pass
                    else:
                        # 案件 #262: force=False 時はDBデータが存在すれば経過時間に関わらず0秒即時返却
                        cached_data = db_data
                        source = "DB"
                        is_fresh = True

        # 鮮度が高いキャッシュがあれば、セマフォを確保して即座に返す (待機なし)
        if is_fresh and cached_data:
            logger.info(f"Using {source} cache for {code} ({asset_type})")
            async with semaphore:
                # スクレイパーのメモリキャッシュを同期
                scraper_instance.cache[code] = cached_data
                return cached_data

        # 2. スクレイピング実行
        if is_cancelled_by_client or await is_client_disconnected(request):
            is_cancelled_by_client = True
            return {"code": code, "error": "Cancelled by user"}

        if is_circuit_open:
            return {"code": code, "error": "アクセス制限等により更新を中断しました", "error_details": {"status_code": 403, "type": "CircuitBreaker"}}

        async with semaphore:
            if is_cancelled_by_client or await is_client_disconnected(request):
                is_cancelled_by_client = True
                return {"code": code, "error": "Cancelled by user"}

            # スクレイピングが必要な場合のみ待機
            wait_time = random.uniform(delay_min, delay_max)
            await asyncio.sleep(wait_time)

            if is_cancelled_by_client or await is_client_disconnected(request):
                is_cancelled_by_client = True
                return {"code": code, "error": "Cancelled by user"}

            if is_circuit_open:
                return {"code": code, "error": "アクセス制限等により更新を中断しました", "error_details": {"status_code": 403, "type": "CircuitBreaker"}}

            result = await asyncio.to_thread(scraper_instance.fetch_data, code)

            async with lock:
                if is_cancelled_by_client or await is_client_disconnected(request):
                    is_cancelled_by_client = True
                    return {"code": code, "error": "Cancelled by user"}

                if not result or "error" in result:
                    consecutive_failures += 1
                    status_code = result.get("error_details", {}).get("status_code") if result else None
                    if status_code == 403:
                        is_circuit_open = True
                        logger.error(f"403エラー検知、中断: {code}")
                    if consecutive_failures >= failure_threshold:
                        is_circuit_open = True
                        logger.error(f"サーキットブレーカー発動: {code}")
                else:
                    consecutive_failures = 0
                    history_manager.save_daily_data(code, asset_type, result)

            return result

    tasks = []
    for asset_info in portfolio:
        code = asset_info['code']
        asset_type = asset_info.get('asset_type', 'jp_stock')

        try:
            scraper_instance = scraper.get_scraper(asset_type)
            tasks.append(fetch_with_smart_cache_bulk(scraper_instance, code, asset_type))
        except ValueError as e:
            logger.warning(f"銘柄 {code} のスクレイパー取得に失敗: {e}")
            async def dummy_task(c=code, at=asset_type): 
                return {"code": c, "asset_type": at, "error": "不明な資産タイプ"}
            tasks.append(dummy_task())

    scraped_results = await asyncio.gather(*tasks)
    if is_cancelled_by_client or await is_client_disconnected(request):
        logger.info("Client disconnected during bulk fetch. Skipping index scraping and returning immediately.")
        return [], {}
    scraped_data_map = {item['code']: item for item in scraped_results if item}

    processed_data = []
    for asset_info in portfolio:
        code = asset_info['code']
        try:
            scraped_data = scraped_data_map.get(code)
            # データが取得できていない場合でも最低限の辞書を作成
            base_scraped = scraped_data or {"error": "データ取得失敗", "code": code}
            merged_data = {**asset_info, **base_scraped}

            # エラーがある場合、詳細なメッセージを生成
            if "error" in merged_data:
                merged_data["error_message"] = generate_error_message(merged_data)

            # 分析情報の付与とDB更新（国内株のみ）
            # ここで例外が起きやすいのでガード
            try:
                merged_data = _enrich_stock_data(merged_data, scraped_data)
            except Exception as e:
                logger.error(f"Error in _enrich_stock_data for {code}: {e}", exc_info=True)
                merged_data["error"] = f"分析計算エラー: {str(e)}"
                merged_data["error_message"] = merged_data["error"]

            # 株式分割アラートのマージ (新規)
            if code in split_alerts_map:
                merged_data["split_alert"] = split_alerts_map[code]
                merged_data.pop("potential_split", None)
                merged_data.pop("potential_split_ratio", None)

            processed_data.append(merged_data)
        except Exception as e:
            logger.error(f"Critical error processing {code}: {e}", exc_info=True)
            # エラーが起きてもリストには追加して500エラーを回避
            err_msg = f"システムエラー: {str(e)}"
            processed_data.append({**asset_info, "error": err_msg, "error_message": err_msg})

    end_time = time.perf_counter()
    duration = end_time - start_time

    total_count = len(portfolio)
    jp_count = sum(1 for a in portfolio if a.get('asset_type', 'jp_stock') == 'jp_stock')
    it_count = sum(1 for a in portfolio if a.get('asset_type') == 'investment_trust')
    us_count = sum(1 for a in portfolio if a.get('asset_type') == 'us_stock')

    # --- 市場指標の取得と過去比較の算出 ---
    market_indices_config = get_config("market_indices", [])
    market_indices_results = []
    
    if market_indices_config:
        index_tasks = []
        index_scraper = scraper.get_scraper('market_index')
        for idx_info in market_indices_config:
            code = idx_info["code"]
            index_tasks.append(fetch_with_smart_cache_bulk(index_scraper, code, 'market_index'))
        
        index_scraped_results = await asyncio.gather(*index_tasks)
        
        for i, idx_result in enumerate(index_scraped_results):
            if not idx_result or "error" in idx_result:
                market_indices_results.append({
                    "name": market_indices_config[i]["name"],
                    "code": market_indices_config[i]["code"],
                    "error": idx_result.get("error") if idx_result else "取得失敗"
                })
                continue
            
            code = idx_result["code"]
            def safe_float(val):
                if val in [None, "N/A", "--", ""]: return 0.0
                try: return float(str(val).replace(',', ''))
                except (ValueError, TypeError): return 0.0

            current_price = safe_float(idx_result.get("price"))
            
            # WoW (前週比)
            date_wow = (now_jst - timedelta(days=7)).strftime("%Y-%m-%d")
            hist_wow = history_manager.get_historical_data_before(code, date_wow)
            wow_percent = "N/A"
            wow_date = None
            if hist_wow and current_price > 0:
                old_price = safe_float(hist_wow.get("price"))
                wow_date = hist_wow.get("_db_date")
                if old_price > 0:
                    wow_percent = round((current_price - old_price) / old_price * 100, 2)
                
            # MoM (前月比)
            date_mom = (now_jst - timedelta(days=30)).strftime("%Y-%m-%d")
            hist_mom = history_manager.get_historical_data_before(code, date_mom)
            mom_percent = "N/A"
            mom_date = None
            if hist_mom and current_price > 0:
                old_price = safe_float(hist_mom.get("price"))
                mom_date = hist_mom.get("_db_date")
                
                # 重複検知: WoWと同じレコードを参照している場合はMoMを無効化
                if mom_date == wow_date:
                    mom_percent = "N/A"
                elif old_price > 0:
                    # 期間の妥当性チェック (例: 60日以上前のデータならMoMとして不適切)
                    try:
                        mom_dt = datetime.strptime(mom_date, "%Y-%m-%d").replace(tzinfo=history_manager.JST)
                        if (now_jst - mom_dt).days > 60:
                            mom_percent = "N/A"
                        else:
                            mom_percent = round((current_price - old_price) / old_price * 100, 2)
                    except:
                        mom_percent = round((current_price - old_price) / old_price * 100, 2)

            if code == "USDJPY=X" or "USD" in code or "ドル円" in market_indices_config[i]["name"]:
                fx_detail = scraper.get_exchange_rate_detail(code)
                if fx_detail:
                    if fx_detail.get("price"):
                        idx_result["price"] = fx_detail.get("price")
                        current_price = safe_float(fx_detail.get("price"))
                    if fx_detail.get("trade_time"):
                        idx_result["trade_time"] = fx_detail.get("trade_time")
                    if fx_detail.get("change") is not None:
                        idx_result["change"] = fx_detail.get("change")
                    if fx_detail.get("change_percent") is not None:
                        idx_result["change_percent"] = fx_detail.get("change_percent")
                    idx_result["high"] = fx_detail.get("high")
                    idx_result["low"] = fx_detail.get("low")
                    idx_result["high_52w"] = fx_detail.get("high_52w")
                    idx_result["low_52w"] = fx_detail.get("low_52w")
                    idx_result["peak_diff_percent"] = fx_detail.get("peak_diff_percent")
                    # 最新為替データをDBにも非破壊で保存
                    try:
                        history_manager.save_daily_data(code, 'market_index', idx_result)
                    except Exception as e:
                        logger.warning(f"Failed to save FX daily data for {code}: {e}")

            # 前日比 (DoD) の欠損検知と前営業日終値からの自律計算・自己修復 (#368)
            chg_val_raw = idx_result.get("change")
            chg_pct_raw = idx_result.get("change_percent")
            is_chg_missing = chg_val_raw in [None, "", "--", "N/A"] or chg_pct_raw in [None, "", "--", "N/A"]

            if is_chg_missing and current_price > 0:
                is_fx_index = code == "USDJPY=X" or "USD" in code or "ドル円" in market_indices_config[i]["name"]
                if is_fx_index:
                    # 為替は日本の祝日中も動くため前日日付を参照
                    base_prev_date = (now_jst - timedelta(days=1)).strftime("%Y-%m-%d")
                else:
                    # 国内指数・先物は東証休業日・祝日を考慮した前営業日を参照
                    prev_bday = get_previous_business_day(now_jst)
                    base_prev_date = prev_bday.strftime("%Y-%m-%d")

                hist_prev = history_manager.get_historical_data_before(code, base_prev_date)
                if hist_prev:
                    prev_close = safe_float(hist_prev.get("price"))
                    if prev_close > 0:
                        diff = current_price - prev_close
                        diff_pct = (diff / prev_close) * 100.0
                        if is_fx_index:
                            idx_result["change"] = f"{diff:+.4f}" if abs(diff) < 1.0 else f"{diff:+.2f}"
                        else:
                            idx_result["change"] = f"{diff:+.2f}"
                        idx_result["change_percent"] = f"{diff_pct:+.2f}%"

                        # 欠損補完データをDBにも自己修復保存
                        try:
                            history_manager.save_daily_data(code, 'market_index', idx_result)
                        except Exception as e:
                            logger.warning(f"Failed to auto-heal save daily data for {code}: {e}")

            idx_entry = {
                "name": idx_result.get("name", market_indices_config[i]["name"]),
                "code": code,
                "price": idx_result.get("price"),
                "change": idx_result.get("change"),
                "change_percent": idx_result.get("change_percent"),
                "trade_time": idx_result.get("trade_time"),
                "high": idx_result.get("high"),
                "low": idx_result.get("low"),
                "high_52w": idx_result.get("high_52w"),
                "low_52w": idx_result.get("low_52w"),
                "peak_diff_percent": idx_result.get("peak_diff_percent"),
                "wow_percent": wow_percent,
                "wow_date": wow_date,
                "mom_percent": mom_percent,
                "mom_date": mom_date,
                "is_future": "先物" in idx_result.get("name", market_indices_config[i]["name"]) or "Future" in idx_result.get("name", market_indices_config[i]["name"]),
                "is_fx": code == "USDJPY=X" or "ドル円" in idx_result.get("name", market_indices_config[i]["name"])
            }
            evaluate_market_volatility(idx_entry)
            market_indices_results.append(idx_entry)

    success_count = sum(1 for r in scraped_results if r and "error" not in r)
    fail_count = total_count - success_count

    # サーキットブレーカーの状況を確認
    is_throttled = any(
        r.get("error_details", {}).get("status_code") == 403 
        for r in scraped_results if r and "error" in r
    )

    metadata = {
        "duration": round(duration, 2),
        "total_count": total_count,
        "success_count": success_count,
        "fail_count": fail_count,
        "jp_count": jp_count,
        "it_count": it_count,
        "us_count": us_count,
        "fetched_at": history_manager.get_now_jst().isoformat(),
        "market_indices": market_indices_results, # 指標データを追加
        "circuit_breaker_triggered": is_throttled,
        "max_stock_allocation_pct": policy_manager_instance.get_max_stock_allocation_pct(),
        "max_sector_allocation_pct": policy_manager_instance.get_max_sector_allocation_pct()
    }

    # 案件 #262: 未更新銘柄を抽出し、バックグラウンド取得を起動
    if not force:
        stale_items = []
        for item in portfolio:
            code = item.get("code")
            if not code: continue
            asset_type = item.get("asset_type", "jp_stock")
            threshold_time = get_cache_threshold_time(asset_type, now_jst, market_times)
            db_data = db_cache_map.get(code)
            if not db_data:
                stale_items.append(item)
            else:
                updated_at_str = db_data.get("_db_updated_at_jst")
                if updated_at_str:
                    try:
                        updated_at = datetime.fromisoformat(updated_at_str).replace(tzinfo=history_manager.JST)
                        if updated_at < threshold_time and (now_jst - updated_at).total_seconds() >= 3600:
                            stale_items.append(item)
                    except ValueError:
                        stale_items.append(item)
                else:
                    stale_items.append(item)

        if stale_items:
            await sync_manager.start_sync_if_needed(stale_items, total_count)

    logger.info(f"[Summary] 銘柄情報の一括取得完了 | 所要時間: {duration:.2f}秒 | 対象: {total_count}件 (成功: {success_count}, 失敗: {fail_count}) | 内訳: 国内株 {jp_count}, 投信 {it_count}, 米国株 {us_count}")

    return processed_data, metadata

# --- APIエンドポイント ---

@app.get("/api/portfolio/sync_status")
async def get_sync_status():
    """バックグラウンドデータ同期の進捗状態を取得する (#262)"""
    return JSONResponse(content=sync_manager.to_dict())

@app.post("/api/portfolio/sync/start")
async def trigger_sync():
    """手動でバックグラウンドデータ同期を起動する (#262)"""
    portfolio = portfolio_manager.load_portfolio()
    stale_items = [item for item in portfolio if item.get("code")]
    await sync_manager.start_sync_if_needed(stale_items, len(portfolio))
    return JSONResponse(content=sync_manager.to_dict())

@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})

@app.get("/analysis", response_class=HTMLResponse)
async def read_analysis(request: Request):
    return templates.TemplateResponse("analysis.html", {"request": request})

@app.get("/api/account-types")
async def get_account_types():
    return ACCOUNT_TYPES

@app.get("/api/security-companies")
async def get_security_companies():
    return SECURITY_COMPANIES

@app.get("/api/highlight-rules")
async def get_highlight_rules():
    return HIGHLIGHT_RULES

@app.get("/api/recent-stocks")
async def get_recent_stocks():
    return recent_stocks_manager.load_recent_codes()

@app.get("/api/stocks")
async def get_stocks(request: Request, force: bool = False, cooldown_check: None = Depends(check_update_cooldown)):
    global last_full_update_time
    processed_data, metadata = await _get_processed_asset_data(request=request, force=force)
    if await is_client_disconnected(request):
        logger.info("Client disconnected at endpoint level. Skipping last_full_update_time update.")
        return {"data": [], "metadata": {}}
    last_full_update_time = datetime.now()
    return {"data": processed_data, "metadata": metadata}

@app.api_route("/api/stocks/csv", methods=["GET", "POST"])
async def download_csv(
    req: Optional[CSVDownloadRequest] = None,
    codes: Optional[str] = Query(None, description="カンマ区切りの銘柄コード"),
    cooldown_check: None = Depends(check_update_cooldown)
):
    global last_full_update_time
    data, _ = await _get_processed_asset_data()
    if not data:
        return StreamingResponse(io.StringIO(""), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=portfolio.csv"})

    target_codes: Optional[List[str]] = None
    if req and req.codes is not None:
        target_codes = req.codes
    elif codes:
        target_codes = [c.strip() for c in codes.split(",") if c.strip()]

    if target_codes is not None:
        code_map = {str(item.get("code")): item for item in data if item.get("code")}
        data = [code_map[c] for c in target_codes if c in code_map]

    csv_data = portfolio_manager.create_csv_data(data)
    filename = f"portfolio_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    response = StreamingResponse(io.StringIO(csv_data), media_type="text/csv")
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"

    last_full_update_time = datetime.now()
    return response

def generate_error_message(scraped_data: dict) -> str:
    """スクレイピング結果のエラー情報からユーザー向けのヒント付きメッセージを生成する"""
    error_msg = scraped_data.get("error", "データ取得に失敗しました")
    details = scraped_data.get("error_details")

    if not details:
        return error_msg

    status_code = details.get("status_code")
    if status_code == 403:
        return f"{error_msg}<br><small>原因: Yahoo!ファイナンスからのアクセス制限(403)が発生しました。10分〜15分ほど時間を置いてから再度お試しください。</small>"
    elif status_code == 404:
        return f"{error_msg}<br><small>原因: 銘柄コードが正しくないか、Yahoo!ファイナンスにデータが存在しません(404)。</small>"
    elif isinstance(status_code, int) and status_code >= 500:
        return f"{error_msg}<br><small>原因: Yahoo!ファイナンス側のサーバーエラー(500系)が発生しています。しばらく待ってから再度お試しください。</small>"
    elif details.get("type") == "ParseError":
        return f"{error_msg}<br><small>原因: ページの構造が変更された可能性があります。アプリのアップデートを確認してください。</small>"

    return f"{error_msg} (Status: {status_code})"

@app.get("/api/stocks/{code}")
async def get_single_stock(code: str):
    asset_info = portfolio_manager.get_stock_info(code)
    if not asset_info:
        raise HTTPException(status_code=404, detail=f"資産コード {code} が見つかりません。")

    asset_type = asset_info.get('asset_type', 'jp_stock')

    try:
        scraper_instance = scraper.get_scraper(asset_type)
        scraped_data = await _fetch_scraped_data_with_cache(code, asset_type, scraper_instance)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if not scraped_data or "error" in scraped_data:
        detail_msg = generate_error_message(scraped_data or {})
        raise HTTPException(status_code=404, detail=detail_msg)

    merged_data = {**asset_info, **scraped_data}

    # 分析情報の付与とDB更新（国内株のみ）
    merged_data = _enrich_stock_data(merged_data, scraped_data)

    return merged_data

@app.post("/api/stocks")
async def add_asset_endpoint(asset: Asset):
    code = asset.code.strip().upper()

    # 銘柄コードの形式から asset_type を自動判定
    if re.match(r'^[A-Z]{1,5}(\.[A-Z]{1,2})?$', code): # 米国株ティッカー (例: AAPL, BRK.B)
        asset_type = "us_stock"
    elif re.match(r'^[0-9]{3,4}[A-Z]?(?:\.[A-Z0-9]{1,2})?$', code): # 国内株コード (例: 7203, 6623.N, 130A, 7203.T)
        asset_type = "jp_stock"
    elif re.match(r'^[A-Z0-9]{10}$', code): # 投資信託コード (仮)
        asset_type = "investment_trust"
    else:
        raise HTTPException(status_code=400, detail=f"無効または未対応の銘柄コード形式です: {code}")

    if asset_type not in ASSET_TYPES:
        raise HTTPException(status_code=400, detail=f"無効な資産タイプです: {asset_type}")

    is_added = portfolio_manager.add_asset(code, asset_type)
    if not is_added:
        return {"status": "exists", "message": f"資産コード {code} は既に追加されています。"}

    try:
        scraper_instance = scraper.get_scraper(asset_type)
        new_asset_data = await _fetch_scraped_data_with_cache(code, asset_type, scraper_instance)
    except ValueError as e:
        portfolio_manager.delete_stocks([code]) # 追加をロールバック
        raise HTTPException(status_code=400, detail=str(e))

    if new_asset_data and "error" not in new_asset_data:
        recent_stocks_manager.add_recent_code(code)
        
        stock_info = portfolio_manager.get_stock_info(code) or {}
        merged_data = {**stock_info, **new_asset_data}
        # 分析情報の付与とDB更新（国内株のみ）
        merged_data = _enrich_stock_data(merged_data, new_asset_data)

        asset_name = merged_data.get("name", "")
        return {"status": "success", "message": f"資産 {code} ({asset_name}) を追加しました。", "stock": merged_data}
    else:
        portfolio_manager.delete_stocks([code]) # 追加をロールバック
        error_message = new_asset_data.get("error", "不明なエラー") if new_asset_data else "不明なエラー"
        return {"status": "error", "message": f"資産 {code} は存在しないか、データの取得に失敗しました: {error_message}", "code": code}


@app.delete("/api/stocks/bulk-delete")
async def bulk_delete_stocks(stock_codes: StockCodesToDelete):
    if not stock_codes.codes:
        raise HTTPException(status_code=400, detail="No stock codes provided for deletion.")
    portfolio_manager.delete_stocks(stock_codes.codes)
    return {"status": "success", "message": f"{len(stock_codes.codes)} stocks deleted."}

@app.post("/api/stocks/{code}/holdings", status_code=201)
async def add_holding_endpoint(code: str, holding: HoldingData):
    if holding.account_type not in ACCOUNT_TYPES:
        raise HTTPException(status_code=400, detail="無効な口座種別です。")
    if holding.purchase_price <= 0 or holding.quantity <= 0:
        raise HTTPException(status_code=400, detail="取得単価と数量は0より大きい値を指定する必要があります。")
    try:
        new_holding_id = portfolio_manager.add_holding(code, holding.dict())
        return {"status": "success", "holding_id": new_holding_id}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

@app.put("/api/holdings/{holding_id}")
async def update_holding_endpoint(holding_id: str, holding: HoldingData):
    if holding.account_type not in ACCOUNT_TYPES:
        raise HTTPException(status_code=400, detail="無効な口座種別です。")
    if holding.purchase_price <= 0 or holding.quantity <= 0:
        raise HTTPException(status_code=400, detail="取得単価と数量は0より大きい値を指定する必要があります。")
    if not portfolio_manager.update_holding(holding_id, holding.dict()):
        raise HTTPException(status_code=404, detail="指定された保有情報が見つかりません。")
    return {"status": "success"}

@app.delete("/api/holdings/{holding_id}")
async def delete_holding_endpoint(holding_id: str):
    if not portfolio_manager.delete_holding(holding_id):
        raise HTTPException(status_code=404, detail="指定された保有情報が見つかりません。")
    return {"status": "success"}

@app.post("/api/holdings/{holding_id}/sell")
async def sell_holding_endpoint(holding_id: str, request: SellHoldingRequest):
    """保有株式の一部または全売却を実行する (#332, #335)"""
    if request.quantity <= 0 or request.sell_price <= 0:
        raise HTTPException(status_code=400, detail="売却数量と売却単価は0より大きい値を指定してください。")
    if request.fee is not None and request.fee < 0:
        raise HTTPException(status_code=400, detail="手数料は0以上の値を指定してください。")
    try:
        result = portfolio_manager.sell_holding(
            holding_id=holding_id,
            quantity=request.quantity,
            sell_price=request.sell_price,
            sold_date=request.sold_date,
            fee_jpy=request.fee or 0.0
        )
        return {"status": "success", "result": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error selling holding {holding_id}: {e}")
        raise HTTPException(status_code=500, detail="売却処理中にエラーが発生しました。")

@app.get("/api/reinvestment-pool")
async def get_reinvestment_pool_endpoint():
    """再投資待機資金プール残高、今年度確定損益、直近売却履歴を取得する (#332)"""
    try:
        current_year = datetime.now().year
        pool_balance = history_manager.get_reinvestment_pool_balance()
        realized_summary = history_manager.get_realized_summary(current_year)
        recent_trades = history_manager.get_realized_trades(current_year)[:10]
        return {
            "status": "success",
            "balance": pool_balance,
            "realized_summary": realized_summary,
            "recent_trades": recent_trades
        }
    except Exception as e:
        logger.error(f"Error fetching reinvestment pool: {e}")
        raise HTTPException(status_code=500, detail="再投資プール情報の取得に失敗しました。")

@app.post("/api/reinvestment-pool/adjust")
async def adjust_reinvestment_pool_endpoint(request: AdjustReinvestmentPoolRequest):
    """再投資待機資金プールの残高を手動微調整またはリセット（0円）する (#332)"""
    if request.balance < 0:
        raise HTTPException(status_code=400, detail="残高は0以上の数値を指定してください。")
    try:
        new_balance = history_manager.set_reinvestment_pool_balance(request.balance, request.currency or "JPY")
        return {"status": "success", "balance": new_balance}
    except Exception as e:
        logger.error(f"Error adjusting reinvestment pool: {e}")
        raise HTTPException(status_code=500, detail="再投資プール残高の調整に失敗しました。")

@app.get("/api/portfolio/analysis")
async def get_portfolio_analysis(force: bool = False, cooldown_check: None = Depends(check_update_cooldown)):
    """保有資産の分析データを返す"""
    global last_full_update_time
    all_assets, metadata = await _get_processed_asset_data(force=force)
    
    # 為替レートを取得
    exchange_rates = {}
    usd_jpy_rate = await asyncio.to_thread(scraper.get_exchange_rate, 'USDJPY=X')
    if usd_jpy_rate:
        exchange_rates["USD"] = usd_jpy_rate
    exchange_rates["JPY"] = 1.0 # 円は常に1.0

    holdings_list = []
    industry_breakdown = {}
    account_type_breakdown = {}
    country_breakdown = {} # 国別ポートフォリオの内訳を追加
    total_annual_dividend = 0
    total_annual_dividend_after_tax = 0

    for asset in all_assets:
        if "error" in asset or not asset.get("holdings"):
            continue

        for holding in asset["holdings"]:
            # portfolio_managerのヘルパー関数で計算
            calculated_holding_data = portfolio_manager.calculate_holding_values(
                asset, holding, exchange_rates, TAX_CONFIG
            )
            
            # 計算結果をholding_detailにマージ
            holding_detail = {**asset, **calculated_holding_data}

            # データを正規化し、フロントエンドで必要なキーを保証する
            if holding_detail.get("asset_type") == "investment_trust":
                holding_detail["industry"] = "投資信託"
            elif "industry" not in holding_detail:
                holding_detail["industry"] = "その他"

            if "market" not in holding_detail:
                holding_detail["market"] = "N/A"

            # 集計 (market_valueが計算可能な場合のみ)
            market_value_jpy = holding_detail.get("market_value")
            if market_value_jpy is not None:
                industry = holding_detail["industry"]
                industry_breakdown[industry] = industry_breakdown.get(industry, 0) + market_value_jpy
                
                account_type = holding.get("account_type", "不明")
                account_type_breakdown[account_type] = account_type_breakdown.get(account_type, 0) + market_value_jpy

                country = "日本"
                if asset.get("asset_type") == "us_stock":
                    country = "米国"
                elif asset.get("asset_type") == "investment_trust":
                    country = "投資信託"
                country_breakdown[country] = country_breakdown.get(country, 0) + market_value_jpy
            
            # 年間配当の合計を加算
            if holding_detail.get("estimated_annual_dividend") and isinstance(holding_detail.get("estimated_annual_dividend"), (int, float)):
                total_annual_dividend += holding_detail["estimated_annual_dividend"]
            if holding_detail.get("estimated_annual_dividend_after_tax") and isinstance(holding_detail.get("estimated_annual_dividend_after_tax"), (int, float)):
                total_annual_dividend_after_tax += holding_detail["estimated_annual_dividend_after_tax"]

            if "holdings" in holding_detail: del holding_detail["holdings"]
            holdings_list.append(holding_detail)

    # 配当構成比の計算
    for item in holdings_list:
        div = item.get("estimated_annual_dividend")
        if total_annual_dividend > 0 and isinstance(div, (int, float)):
            item["dividend_contribution"] = (div / total_annual_dividend) * 100
        else:
            item["dividend_contribution"] = 0

    # フロントエンド表示用に、Noneを"N/A"に変換
    # 履歴保存のために変換前のデータを保持しておく
    raw_holdings_list = [item.copy() for item in holdings_list]

    display_keys_to_convert = ["price", "market_value", "profit_loss", "profit_loss_rate", "estimated_annual_dividend", "estimated_annual_dividend_after_tax"]
    for item in holdings_list:
        for key in display_keys_to_convert:
            if item.get(key) is None:
                item[key] = "N/A"

    # --- 履歴データの保存 (半自動: 分析ページアクセス時に保存) ---
    previous_summary = None
    try:
        # 非同期で実行するのが理想だが、SQLiteへの書き込みは高速なため、
        # 簡易的に同期処理で行う（デグレリスク低減のため複雑な非同期処理は避ける）。
        # N/A変換前の生データ(raw_holdings_list)を渡す
        history_manager.save_snapshot(raw_holdings_list)
        
        # 保存後に30日前のデータを取得 (なければそれ以前の最新)
        now_jst = history_manager.get_now_jst()
        target_date = (now_jst - timedelta(days=30)).strftime("%Y-%m-%d")
        previous_summary = history_manager.get_summary_before(target_date)
    except Exception as e:
        logger.error(f"Error saving history snapshot or getting previous summary: {e}")
    # -------------------------------------------------------

    # --- ポートフォリオの統計情報(加重平均など)を計算 ---
    summary_stats = portfolio_manager.calculate_portfolio_stats(raw_holdings_list)
    # ---------------------------------------------------

    # --- 業種別サマリー (industry_summary) の詳細集計 ---
    industry_summary_map = {}
    total_mv = sum(item.get("market_value") for item in raw_holdings_list if isinstance(item.get("market_value"), (int, float)))

    for item in raw_holdings_list:
        industry = item.get("industry", "その他")
        mv = item.get("market_value") or 0
        pl = item.get("profit_loss") or 0
        div = item.get("estimated_annual_dividend_after_tax") or 0
        code = item.get("code")

        if industry not in industry_summary_map:
            industry_summary_map[industry] = {
                "name": industry,
                "market_value": 0,
                "profit_loss": 0,
                "annual_dividend_after_tax": 0,
                "codes": set(),
                "investment_value": 0
            }
        
        target = industry_summary_map[industry]
        target["market_value"] += mv
        target["profit_loss"] += pl
        target["annual_dividend_after_tax"] += div
        target["codes"].add(code)
        # 損益率計算用の投資額 (評価額 - 損益)
        target["investment_value"] += (mv - pl)

    industry_summary = []
    for ind, data in industry_summary_map.items():
        mv = data["market_value"]
        iv = data["investment_value"]
        summary = {
            "name": data["name"],
            "market_value": mv,
            "market_value_ratio": (mv / total_mv * 100) if total_mv > 0 else 0,
            "profit_loss": data["profit_loss"],
            "profit_loss_rate": (data["profit_loss"] / iv * 100) if iv > 0 else 0,
            "annual_dividend_after_tax": data["annual_dividend_after_tax"],
            "yield_after_tax": (data["annual_dividend_after_tax"] / mv * 100) if mv > 0 else 0,
            "stock_count": len(data["codes"])
        }
        industry_summary.append(summary)

    # 評価額順にソート
    industry_summary = sorted(industry_summary, key=lambda x: x["market_value"], reverse=True)

    # --- 資産変動ランキング (TOP10) を計算 (#261, #270) ---
    daily_change_rankings = portfolio_manager.calculate_daily_change_rankings(raw_holdings_list, exchange_rates)
    monthly_change_rankings = portfolio_manager.calculate_monthly_change_rankings(raw_holdings_list, exchange_rates)
    # --- 本日の業種別資産増減サマリーを計算 (#317) ---
    daily_industry_changes = portfolio_manager.calculate_daily_industry_changes(raw_holdings_list, exchange_rates)
    # --------------------------------------------------

    # --- 利確・銘柄入替検討リスト (profit_taking_candidates) の抽出 ✕ 口座横断合算 (#273 #277) ---
    profit_taking_grouped = {}
    for item in raw_holdings_list:
        code = item.get("code")
        if not code:
            continue
        if code not in profit_taking_grouped:
            profit_taking_grouped[code] = {
                "code": code,
                "name": item.get("name"),
                "asset_type": item.get("asset_type", "jp_stock"),
                "quantity": 0,
                "market_value": 0.0,
                "profit_loss": 0.0,
                "estimated_annual_dividend": 0.0,
            }
        
        g = profit_taking_grouped[code]
        g["quantity"] += item.get("quantity", 0) or 0
        g["market_value"] += item.get("market_value", 0.0) or 0.0
        g["profit_loss"] += item.get("profit_loss", 0.0) or 0.0
        g["estimated_annual_dividend"] += item.get("estimated_annual_dividend", 0.0) or 0.0

    profit_taking_candidates = []
    for code, g in profit_taking_grouped.items():
        pl = g["profit_loss"]
        div = g["estimated_annual_dividend"]
        mv = g["market_value"]
        if isinstance(pl, (int, float)) and isinstance(div, (int, float)) and pl > 0 and div > 0:
            pt_signal = portfolio_manager.calculate_profit_taking_signal(pl, div)
            if pt_signal and pt_signal.get("level", 0) >= 1:
                g["dividend_years_ratio"] = pt_signal["dividend_years_ratio"]
                g["profit_taking_badge"] = pt_signal
                if isinstance(mv, (int, float)) and mv > 0:
                    g["dividend_yield"] = round((div / mv) * 100, 2)
                else:
                    g["dividend_yield"] = None
                profit_taking_candidates.append(g)

    profit_taking_candidates = sorted(profit_taking_candidates, key=lambda x: x["dividend_years_ratio"], reverse=True)
    for i, candidate in enumerate(profit_taking_candidates, 1):
        candidate["rank"] = i
    # -------------------------------------------------------------------------

    # --- 集中投資リスク・総資産上限超過/間近サマリー (Issue #404) ---
    max_ratio_pct = policy_manager_instance.get_max_stock_allocation_pct()
    grouped_conc = {}
    for item in raw_holdings_list:
        code = item.get("code")
        if not code:
            continue
        mv = item.get("market_value")
        qty = item.get("quantity") or 0
        if code not in grouped_conc:
            grouped_conc[code] = {
                "code": code,
                "name": item.get("name") or code,
                "asset_type": item.get("asset_type", "jp_stock"),
                "market_value": 0.0,
                "quantity": 0.0
            }
        if isinstance(mv, (int, float)):
            grouped_conc[code]["market_value"] += float(mv)
        if isinstance(qty, (int, float)):
            grouped_conc[code]["quantity"] += float(qty)

    over_limit_stocks = []
    near_limit_stocks = []
    total_holding_stocks = 0
    for g in grouped_conc.values():
        if g["market_value"] > 0 or g["quantity"] > 0:
            total_holding_stocks += 1
        if total_mv > 0 and g["market_value"] > 0:
            c_flag = _build_concentration_flag(g["market_value"], total_mv, max_ratio_pct, asset_type=g["asset_type"])
            ratio = c_flag["current_ratio_pct"]
            if c_flag["is_over_limit"]:
                over_limit_stocks.append({
                    "code": g["code"],
                    "name": g["name"],
                    "asset_type": g["asset_type"],
                    "market_value": round(g["market_value"]),
                    "current_ratio_pct": ratio,
                    "over_amount_jpy": abs(c_flag["remaining_budget_jpy"])
                })
            elif ratio >= max_ratio_pct * 0.8:
                near_limit_stocks.append({
                    "code": g["code"],
                    "name": g["name"],
                    "asset_type": g["asset_type"],
                    "market_value": round(g["market_value"]),
                    "current_ratio_pct": ratio,
                    "remaining_budget_jpy": max(0, c_flag["remaining_budget_jpy"])
                })

    over_limit_stocks.sort(key=lambda x: x["current_ratio_pct"], reverse=True)
    near_limit_stocks.sort(key=lambda x: x["current_ratio_pct"], reverse=True)
    concentration_summary = {
        "max_ratio_pct": max_ratio_pct,
        "total_holding_stocks": total_holding_stocks,
        "over_limit_stocks": over_limit_stocks[:10],
        "near_limit_stocks": near_limit_stocks[:10]
    }
    # -------------------------------------------------------------------------

    last_full_update_time = datetime.now()
    return {
        "holdings_list": holdings_list,
        "industry_breakdown": industry_breakdown,
        "industry_summary": industry_summary, # 追加
        "daily_industry_changes": daily_industry_changes, # 追加 (#317)
        "account_type_breakdown": account_type_breakdown,
        "country_breakdown": country_breakdown,
        "total_annual_dividend": total_annual_dividend,
        "total_annual_dividend_after_tax": total_annual_dividend_after_tax,
        "summary_stats": summary_stats,
        "concentration_summary": concentration_summary, # 追加 (#404)
        "daily_change_rankings": daily_change_rankings, # 追加 (#261)
        "monthly_change_rankings": monthly_change_rankings, # 追加 (#270)
        "profit_taking_candidates": profit_taking_candidates, # 追加 (#273)
        "metadata": metadata,
        "previous_summary": previous_summary, # 過去サマリーを追加
        "reinvestment_pool": {
            "balance": history_manager.get_reinvestment_pool_balance(),
            "realized_summary": history_manager.get_realized_summary(datetime.now().year)
        },
    }


@app.get("/api/portfolio/analysis/csv")
async def download_analysis_csv():
    analysis_data = await get_portfolio_analysis()
    holdings_list = analysis_data.get("holdings_list", [])
    if not holdings_list:
        return StreamingResponse(io.StringIO(""), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=portfolio_analysis.csv"})
    csv_data = portfolio_manager.create_analysis_csv_data(holdings_list)
    filename = f"portfolio_analysis_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    response = StreamingResponse(io.StringIO(csv_data), media_type="text/csv")
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"
    return response

@app.get("/api/history/summary")
async def get_history_summary():
    """月次履歴のサマリーを取得する"""
    return history_manager.get_monthly_summary()

# --- 株式分割関連モデル & API (Issue #216) ---

class ApplySplitRequest(BaseModel):
    code: str
    ratio: float

class DismissSplitRequest(BaseModel):
    code: str

def get_stock_name_from_db(code: str) -> Optional[str]:
    """DBの履歴から銘柄名を取得する"""
    try:
        with sqlite3.connect(history_manager.DB_FILE) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM portfolio_history WHERE code = ? ORDER BY id DESC LIMIT 1", (code,))
            row = cursor.fetchone()
            if row: return row[0]
            cursor.execute("SELECT data_json FROM daily_analysis WHERE code = ? ORDER BY date DESC LIMIT 1", (code,))
            row = cursor.fetchone()
            if row:
                data = json.loads(row[0])
                if "name" in data: return data["name"]
        return None
    except:
        return None

@app.get("/api/split-alerts")
async def get_split_alerts():
    """保留中の株式分割アラート一覧を取得し、適用プレビューを生成する"""
    try:
        alerts = history_manager.get_pending_split_alerts()
        portfolio_data = portfolio_manager.load_portfolio()
        portfolio_dict = {item["code"]: item for item in portfolio_data}
        
        results = []
        for alert in alerts:
            code = alert["code"]
            ratio = alert["ratio"]
            if code in portfolio_dict:
                stock = portfolio_dict[code]
                name = get_stock_name_from_db(code) or code
                
                holdings = stock.get("holdings", [])
                preview_holdings = []
                total_qty = 0.0
                for h in holdings:
                    purchase_price = float(h.get("purchase_price", 0) or 0)
                    quantity = float(h.get("quantity", 0) or 0)
                    total_qty += quantity
                    
                    # プレビュー計算
                    new_price = round(purchase_price / ratio, 2)
                    new_qty = round(quantity * ratio, 6)
                    
                    preview_holdings.append({
                        "id": h.get("id"),
                        "account_type": h.get("account_type"),
                        "security_company": h.get("security_company"),
                        "purchase_price": purchase_price,
                        "quantity": quantity,
                        "new_purchase_price": new_price,
                        "new_quantity": new_qty
                    })
                
                is_non_holding = (total_qty == 0 or len(preview_holdings) == 0)
                
                results.append({
                    "code": code,
                    "name": name,
                    "ratio": ratio,
                    "detected_date": alert["detected_date"],
                    "total_quantity": total_qty,
                    "is_non_holding": is_non_holding,
                    "holdings": preview_holdings
                })
        return results
    except Exception as e:
        logger.error(f"Error fetching split alerts: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/split-alerts/apply")
async def apply_split_alert(req: ApplySplitRequest):
    """株式分割を portfolio.json および DB過去時系列に適用し、アラートを解消する"""
    code = req.code
    ratio = req.ratio
    
    if ratio <= 0:
        raise HTTPException(status_code=400, detail="Invalid split ratio")
        
    try:
        with portfolio_manager.portfolio_lock():
            portfolio_data = portfolio_manager.load_portfolio()
            target_stock = None
            for stock in portfolio_data:
                if stock["code"] == code:
                    target_stock = stock
                    break
            
            if not target_stock:
                raise HTTPException(status_code=404, detail="Stock not found in portfolio")
                
            # 保有情報の補正 (数量が存在する場合のみ)
            for h in target_stock.get("holdings", []):
                if h.get("purchase_price"):
                    h["purchase_price"] = round(float(h["purchase_price"]) / ratio, 2)
                if h.get("quantity"):
                    h["quantity"] = round(float(h["quantity"]) * ratio, 6)
                
            # 保存
            portfolio_manager.save_portfolio(portfolio_data)
            
        # DB内の過去時系列株価 (stock_price_history) も自動分割補正
        try:
            from sync_history import HistorySyncTool
            sync_tool = HistorySyncTool()
            sync_tool.apply_split_adjustment(code, ratio)
            logger.info(f"Successfully applied DB split adjustment for {code} with ratio {ratio}")
        except Exception as db_e:
            logger.warning(f"Failed to apply DB split adjustment for {code}: {db_e}")

        # DB内の daily_analysis キャッシュ配当・利回りデータも自動分割補正 (#330)
        try:
            cached_data = history_manager.get_latest_daily_data(code)
            if cached_data:
                cached_dps = float(cached_data.get("annual_dividend") or 0)
                div_hist = cached_data.get("dividend_history", {})
                should_adjust_dps = False
                
                if cached_dps > 0 and div_hist:
                    cur_y = datetime.now().year
                    future_candidates = [div_hist[y] for y in [str(cur_y), str(cur_y + 1), str(cur_y + 2)] if y in div_hist and float(div_hist[y]) > 0]
                    if future_candidates:
                        latest_fut = float(future_candidates[-1])
                        if 0.8 * ratio <= (cached_dps / latest_fut) <= 1.2 * ratio:
                            should_adjust_dps = True
                elif cached_dps > 0:
                    # 詳細履歴がない場合でも、株価に対する利回りが不自然に高い（分割前DPSが残っている）場合は比率で調整
                    p_chk = float(str(cached_data.get("price") or 0).replace(',', ''))
                    if p_chk > 0 and (cached_dps / p_chk * 100) > 4.5:
                        should_adjust_dps = True

                if should_adjust_dps:
                    new_dps = round(cached_dps / ratio, 2)
                    cached_data["annual_dividend"] = new_dps
                    p_val = float(str(cached_data.get("price") or 0).replace(',', ''))
                    if p_val > 0:
                        cached_data["yield"] = f"{(new_dps / p_val) * 100:.2f}"
                        cached_data["dividend_yield"] = float(cached_data["yield"])
                    history_manager.save_daily_data(code, cached_data.get("asset_type", "jp_stock"), cached_data)
                    logger.info(f"Successfully adjusted daily_analysis dividend for {code}: {cached_dps} -> {new_dps}")
        except Exception as div_e:
            logger.warning(f"Failed to adjust daily_analysis dividend for {code}: {div_e}")

        # アラートのステータス更新
        history_manager.update_split_alert_status(code, 'applied')
        return {"status": "success", "message": f"Successfully applied split for {code}"}
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error applying split alert: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/split-alerts/dismiss")
async def dismiss_split_alert(req: DismissSplitRequest):
    """株式分割アラートを無視（非表示）にする"""
    code = req.code
    try:
        success = history_manager.update_split_alert_status(code, 'dismissed')
        if success:
            return {"status": "success", "message": f"Dismissed split alert for {code}"}
        else:
            raise HTTPException(status_code=404, detail="Alert not found")
    except Exception as e:
        logger.error(f"Error dismissing split alert: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/split-history")
async def get_split_history():
    """過去すべての株式分割・併合履歴を取得する"""
    try:
        alerts = history_manager.get_all_split_alerts()
        results = []
        for alert in alerts:
            code = alert["code"]
            name = get_stock_name_from_db(code) or code
            results.append({
                "code": code,
                "name": name,
                "ratio": alert["ratio"],
                "detected_date": alert["detected_date"],
                "status": alert["status"],
                "updated_at_jst": alert["updated_at_jst"]
            })
        return results
    except Exception as e:
        logger.error(f"Error fetching split history: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# --- 投資方針 & LLM 診断関連 API ---
class InvestmentPolicySaveRequest(BaseModel):
    api_key: Optional[str] = None
    selected_model: Optional[str] = None
    policy_prompt: Optional[str] = None
    max_stock_allocation_pct: Optional[float] = None
    max_sector_allocation_pct: Optional[float] = None
    reset: bool = False

class LLMDiagnoseRequest(BaseModel):
    code: str
    asset_type: str = "jp_stock"
    force: bool = False

policy_manager_instance = InvestmentPolicyManager()
llm_service_instance = LLMDiagnosisService(policy_manager_instance)

@app.get("/api/investment-policy")
async def get_investment_policy():
    """現在の投資方針およびLLM設定（APIキーマスク化済み）を取得"""
    try:
        return policy_manager_instance.get_masked_config()
    except Exception as e:
        logger.error(f"Error fetching investment policy: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/investment-policy")
async def save_investment_policy(req: InvestmentPolicySaveRequest):
    """投資方針またはLLM設定を保存/リセット"""
    try:
        if req.reset:
            policy_manager_instance.reset_policy_prompt()
        else:
            policy_manager_instance.save_config(
                api_key=req.api_key,
                selected_model=req.selected_model,
                policy_prompt=req.policy_prompt,
                max_stock_allocation_pct=req.max_stock_allocation_pct,
                max_sector_allocation_pct=req.max_sector_allocation_pct
            )
        # 投資方針更新成功時にLLMキャッシュを一括破棄
        llm_service_instance.clear_cache()
        return policy_manager_instance.get_masked_config()
    except Exception as e:
        logger.error(f"Error saving investment policy: {e}")
        raise HTTPException(status_code=500, detail=str(e))

async def fetch_asset_data_smart_cached(code: str, asset_type: str = "jp_stock") -> Tuple[Dict[str, Any], bool]:
    """
    指定された単一銘柄のスマートキャッシュ・リアルタイムデータを取得する。
    1. メモリキャッシュまたは直接スクレイピング
    2. 失敗時はSQLite日次データから復元
    """
    try:
        scraper_instance = scraper.get_scraper(asset_type)
        data = await asyncio.to_thread(scraper_instance.fetch_data, code)
        if data and not data.get("error"):
            return data, True
            
        db_data = history_manager.get_latest_daily_data(code)
        if db_data:
            return db_data, True
            
        if data:
            return data, False
            
        return {"code": code, "asset_type": asset_type, "error": "データが取得できませんでした"}, False
    except Exception as e:
        logger.error(f"Error in fetch_asset_data_smart_cached for {code}: {e}")
        return {"code": code, "asset_type": asset_type, "error": str(e)}, False

def _get_current_month_anomaly_recommendation() -> Dict[str, Any]:
    """
    当月（JST基準）の投資アノマリー・購入おすすめ率・スタンス・定量目安を
    DBキャッシュベースで軽量構築する (#403)。失敗時は安全な空辞書を返す。
    """
    try:
        now_jst = history_manager.get_now_jst()
        month = now_jst.month
        data = _load_anomaly_rules_data()
        raw_monthly_map = data.get("monthly_anomalies", {})
        month_info = raw_monthly_map.get(str(month)) or raw_monthly_map.get(month)
        if not isinstance(month_info, dict) or not month_info:
            return {}

        anomaly_ctx = _build_current_anomaly_context(dt=now_jst, monthly_map=raw_monthly_map)
        buy_rec = _calculate_anomaly_buy_recommendation(
            month_info,
            is_current_month=True,
            anomaly_context=anomaly_ctx
        )

        return {
            "month": month,
            "title": str(month_info.get("title") or f"{month}月のアノマリー"),
            "summary": str(month_info.get("summary") or ""),
            "score": buy_rec["score"],
            "base_score": buy_rec["base_score"],
            "is_realtime_adjusted": buy_rec["is_realtime_adjusted"],
            "stance": buy_rec["stance"],
            "stance_label": buy_rec["stance_label"],
            "target_criteria": buy_rec["target_criteria"],
            "target_metrics": buy_rec["target_metrics"],
            "factors": buy_rec.get("factors", [])
        }
    except Exception as e:
        logger.warning(f"Failed to build current month anomaly recommendation: {e}")
        return {}


def _calc_unit_price_jpy(asset_data: Dict[str, Any], usd_jpy_rate: Optional[float] = None) -> float:
    """現在株価を円建て単価に変換する (#404)。取得不能時は 0.0。"""
    try:
        raw_p = str(asset_data.get("price", "")).replace(",", "").strip()
        if not raw_p or raw_p in ("N/A", "---", "--"):
            return 0.0
        p = float(raw_p)
        if p <= 0:
            return 0.0
        is_usd = (asset_data.get("asset_type") == "us_stock" or asset_data.get("currency") == "USD")
        if is_usd:
            if usd_jpy_rate is None or usd_jpy_rate <= 0:
                return 0.0
            return p * float(usd_jpy_rate)
        return p
    except (ValueError, TypeError):
        return 0.0


def _resolve_asset_sector(asset_data: Dict[str, Any]) -> str:
    """銘柄データから業種（セクター）名を正規化抽出する (#405)"""
    asset_type = asset_data.get("asset_type", "jp_stock")
    if asset_type == "investment_trust":
        return "投資信託"
    ind = str(asset_data.get("industry") or "").strip()
    if ind and ind not in ("N/A", "--", "-"):
        return ind
    if asset_type == "us_stock":
        return "米国株式"
    return "未分類"


def _build_sector_concentration_flag(
    sector_name: str,
    sector_market_value: float,
    total_assets: float,
    max_sector_pct: float
) -> Dict[str, Any]:
    """
    業種（セクター）別の総資産比率および設定上限超過フラグを構築する (#405)。
    total_assets <= 0、sector_market_value <= 0、または未分類セクター時は誤判定防止のため非超過とする。
    """
    try:
        mv = float(sector_market_value or 0.0)
    except (ValueError, TypeError):
        mv = 0.0
    try:
        tot = float(total_assets or 0.0)
    except (ValueError, TypeError):
        tot = 0.0
    try:
        max_pct = float(max_sector_pct or 15.0)
    except (ValueError, TypeError):
        max_pct = 15.0

    sec_label = str(sector_name or "未分類")
    if tot <= 0 or mv <= 0 or sec_label in ("", "未分類", "その他"):
        return {
            "sector_name": sec_label,
            "is_over_limit": False,
            "is_near_limit": False,
            "current_ratio_pct": 0.0,
            "max_ratio_pct": round(max_pct, 1),
            "sector_market_value": round(max(0.0, mv)),
            "remaining_budget_jpy": round(max(0.0, tot * (max_pct / 100.0) - max(0.0, mv))) if tot > 0 else 0,
            "warning_message": ""
        }

    current_ratio_pct = round((mv / tot) * 100.0, 2)
    is_over_limit = current_ratio_pct > max_pct
    is_near_limit = (not is_over_limit) and (current_ratio_pct >= max_pct * 0.8)
    remaining_budget_jpy = round(tot * (max_pct / 100.0) - mv)
    warning_message = (
        f"⚠️ 業種集中注意（{sec_label}: 現在 {current_ratio_pct:.1f}% / 上限 {max_pct:.1f}% 超過）"
        if is_over_limit
        else (f"🟡 業種上限接近（{sec_label}: 現在 {current_ratio_pct:.1f}% / 上限 {max_pct:.1f}%）" if is_near_limit else "")
    )

    return {
        "sector_name": sec_label,
        "is_over_limit": is_over_limit,
        "is_near_limit": is_near_limit,
        "current_ratio_pct": current_ratio_pct,
        "max_ratio_pct": round(max_pct, 1),
        "sector_market_value": round(mv),
        "remaining_budget_jpy": remaining_budget_jpy,
        "warning_message": warning_message
    }


def _build_concentration_flag(
    holding_market_value: float,
    total_assets: float,
    max_ratio_pct: float,
    unit_price_jpy: float = 0.0,
    asset_type: str = "jp_stock"
) -> Dict[str, Any]:
    """
    保有銘柄評価額の総資産比率、設定上限超過フラグ、および残り購入余力（金額・株数）を構築する (#399, #404)。
    total_assets <= 0 の場合はゼロ除算および誤超過判定を防ぐためスキップ扱いとする。
    """
    try:
        mv = float(holding_market_value or 0.0)
    except (ValueError, TypeError):
        mv = 0.0
    try:
        tot = float(total_assets or 0.0)
    except (ValueError, TypeError):
        tot = 0.0
    try:
        max_pct = float(max_ratio_pct or 3.0)
    except (ValueError, TypeError):
        max_pct = 3.0
    try:
        unit_p = float(unit_price_jpy or 0.0)
    except (ValueError, TypeError):
        unit_p = 0.0

    unit_label = "口" if asset_type == "investment_trust" else "株"

    if tot <= 0:
        return {
            "is_over_limit": False,
            "current_ratio_pct": 0.0,
            "max_ratio_pct": round(max_pct, 1),
            "holding_market_value": round(max(0.0, mv)),
            "total_assets": 0,
            "max_allowed_value": 0,
            "remaining_budget_jpy": 0,
            "remaining_shares": 0,
            "unit_label": unit_label,
            "warning_message": ""
        }

    max_allowed_value = tot * (max_pct / 100.0)
    remaining_budget_jpy = round(max_allowed_value - max(0.0, mv))

    if mv <= 0:
        rem_shares = int(remaining_budget_jpy // unit_p) if (asset_type != "investment_trust" and unit_p > 0 and remaining_budget_jpy > 0) else 0
        return {
            "is_over_limit": False,
            "current_ratio_pct": 0.0,
            "max_ratio_pct": round(max_pct, 1),
            "holding_market_value": 0,
            "total_assets": round(tot),
            "max_allowed_value": round(max_allowed_value),
            "remaining_budget_jpy": remaining_budget_jpy,
            "remaining_shares": rem_shares,
            "unit_label": unit_label,
            "warning_message": ""
        }

    current_ratio_pct = round((mv / tot) * 100.0, 2)
    is_over_limit = current_ratio_pct > max_pct
    rem_shares = int(remaining_budget_jpy // unit_p) if (asset_type != "investment_trust" and not is_over_limit and unit_p > 0 and remaining_budget_jpy > 0) else 0
    warning_message = (
        f"⚠️ 保有比率 {current_ratio_pct:.1f}% (上限 {max_pct:.1f}% 超過 / +{abs(remaining_budget_jpy):,}円) — 買いすぎ注意"
        if is_over_limit
        else ""
    )

    return {
        "is_over_limit": is_over_limit,
        "current_ratio_pct": current_ratio_pct,
        "max_ratio_pct": round(max_pct, 1),
        "holding_market_value": round(mv),
        "total_assets": round(tot),
        "max_allowed_value": round(max_allowed_value),
        "remaining_budget_jpy": remaining_budget_jpy,
        "remaining_shares": rem_shares,
        "unit_label": unit_label,
        "warning_message": warning_message
    }


async def _get_usd_jpy_rate_safe() -> Optional[float]:
    """ドル円為替レートを安全に取得する（スクレイパー失敗時はDBキャッシュへフォールバック）"""
    try:
        rate = await asyncio.to_thread(scraper.get_exchange_rate, "USDJPY=X")
        if rate is not None and float(rate) > 0:
            return float(rate)
    except Exception as e:
        logger.warning(f"Failed to fetch USDJPY=X rate: {e}")

    try:
        db_fx = history_manager.get_latest_daily_data("USDJPY=X")
        if db_fx and db_fx.get("price") not in (None, "", "N/A", "--"):
            val = float(str(db_fx["price"]).replace(",", ""))
            if val > 0:
                return val
    except Exception as e:
        logger.warning(f"Failed to load USDJPY=X from DB cache: {e}")
    return None


def _calc_asset_holding_market_value_jpy(
    asset_data: Dict[str, Any],
    holdings: List[Dict[str, Any]],
    usd_jpy_rate: Optional[float]
) -> Optional[float]:
    """複数口座分の保有リストから円建て保有評価額合計を算出する (#399)"""
    if not holdings:
        return 0.0

    asset_copy = dict(asset_data)
    asset_type = asset_copy.get("asset_type", "jp_stock")
    if asset_type == "us_stock" and not asset_copy.get("currency"):
        asset_copy["currency"] = "USD"

    is_usd = asset_copy.get("currency") == "USD"
    if is_usd and (usd_jpy_rate is None or usd_jpy_rate <= 0):
        # 為替不明時にドルを円と誤認して過小/過大評価するのを防ぐ
        return None

    exchange_rates = {"JPY": 1.0, "USD": float(usd_jpy_rate) if usd_jpy_rate else 1.0}
    total_mv = 0.0
    has_valid = False
    for h in holdings:
        try:
            qty = float(h.get("quantity", 0) or 0)
            if qty <= 0:
                continue
            vals = portfolio_manager.calculate_holding_values(asset_copy, h, exchange_rates, TAX_CONFIG)
            mv = vals.get("market_value")
            if isinstance(mv, (int, float)):
                total_mv += float(mv)
                has_valid = True
        except Exception:
            continue

    return total_mv if has_valid else 0.0


@app.post("/api/llm/diagnose")
async def diagnose_stock_with_llm(req: LLMDiagnoseRequest):
    """指定された銘柄コードのLLM適合診断を実行"""
    try:
        code = req.code
        asset_type = req.asset_type
        
        # 現在の資産データ（キャッシュ/最新）を取得
        asset_data, is_cached = await fetch_asset_data_smart_cached(code, asset_type)
        if not asset_data or asset_data.get("error"):
            err_msg = asset_data.get("error_message") if isinstance(asset_data, dict) else None
            raise HTTPException(status_code=400, detail=err_msg or f"銘柄コード {code} のデータが取得できませんでした。")

        # 評価ロジックを補完・実行
        try:
            enriched_data, _ = _enrich_stock_data([asset_data], asset_type)
            stock_data = enriched_data[0] if enriched_data else asset_data
        except Exception as ee:
            logger.warning(f"Failed to enrich stock data for {code}: {ee}")
            stock_data = asset_data

        # ポートフォリオサマリー（総評価額など）を取得 (#304)
        portfolio_summary = {}
        try:
            now_jst = history_manager.get_now_jst()
            today_str = now_jst.strftime("%Y-%m-%d")
            latest_sum = history_manager.get_summary_before(today_str)
            if latest_sum and latest_sum.get("total_market_value"):
                portfolio_summary = dict(latest_sum)
        except Exception as pe:
            logger.warning(f"Failed to fetch portfolio summary for {code}: {pe}")

        # 集中投資上限超過フラグ・業種集中フラグの算出 (#399, #405)
        max_ratio_pct = policy_manager_instance.get_max_stock_allocation_pct()
        max_sector_pct = policy_manager_instance.get_max_sector_allocation_pct()
        total_assets = 0.0
        try:
            total_assets = float(portfolio_summary.get("total_market_value") or 0.0)
        except (ValueError, TypeError):
            total_assets = 0.0

        holding_mv = 0.0
        sector_mv = 0.0
        target_sector = _resolve_asset_sector(stock_data)
        usd_jpy_rate = None
        is_usd_asset = (asset_type == "us_stock" or stock_data.get("currency") == "USD")
        portfolio_list = []
        try:
            portfolio_list = portfolio_manager.load_portfolio() or []
            matched_pf = next((p for p in portfolio_list if str(p.get("code")) == str(code)), None)
            holdings = matched_pf.get("holdings", []) if isinstance(matched_pf, dict) else []

            has_any_us_holding = is_usd_asset or any(
                (p.get("asset_type") == "us_stock") and p.get("holdings")
                for p in portfolio_list
            )
            if has_any_us_holding and (holdings or total_assets > 0):
                usd_jpy_rate = await _get_usd_jpy_rate_safe()
            if holdings:
                calc_mv = _calc_asset_holding_market_value_jpy(stock_data, holdings, usd_jpy_rate)
                holding_mv = calc_mv if calc_mv is not None else 0.0
                sector_mv += holding_mv

            # DBキャッシュから同一セクターの他銘柄保有評価額を外部通信なしで合算 (#405)
            if total_assets > 0 and target_sector not in ("", "未分類", "その他") and len(portfolio_list) > 0:
                db_cache_map = history_manager.get_latest_daily_data_all() or {}
                for pf_item in portfolio_list:
                    pf_code = str(pf_item.get("code", ""))
                    if not pf_code or pf_code == str(code):
                        continue  # 対象銘柄自身は最新 stock_data で計上済みのため二重計上防止
                    pf_holdings = pf_item.get("holdings", [])
                    if not pf_holdings:
                        continue
                    cached_info = db_cache_map.get(pf_code) or {}
                    merged_info = {**cached_info, **pf_item}
                    if _resolve_asset_sector(merged_info) == target_sector:
                        mv_other = _calc_asset_holding_market_value_jpy(merged_info, pf_holdings, usd_jpy_rate)
                        if mv_other is not None and mv_other > 0:
                            sector_mv += mv_other
        except Exception as ce:
            logger.warning(f"Failed to compute holding/sector market value for {code}: {ce}")
            holding_mv = 0.0

        unit_price_jpy = _calc_unit_price_jpy(stock_data, usd_jpy_rate)
        concentration_flag = _build_concentration_flag(
            holding_mv,
            total_assets,
            max_ratio_pct,
            unit_price_jpy=unit_price_jpy,
            asset_type=asset_type
        )
        effective_total_for_sector = max(total_assets, sector_mv) if total_assets > 0 else 0.0
        sector_concentration_flag = _build_sector_concentration_flag(
            target_sector,
            sector_mv,
            effective_total_for_sector,
            max_sector_pct
        )
        anomaly_context = _get_current_month_anomaly_recommendation()

        # LLM診断サービス呼び出し (forceフラグ、集中投資フラグ、業種集中フラグ、アノマリーコンテキストを引き渡し)
        res = llm_service_instance.diagnose_stock(
            stock_data,
            portfolio_summary,
            force=req.force,
            concentration_flag=concentration_flag,
            anomaly_context=anomaly_context,
            sector_concentration_flag=sector_concentration_flag
        )
        # キャッシュヒット時も含め、常に最新の保有比率・業種比率フラグおよびアノマリーコンテキストを返却する (#399, #403, #405)
        if isinstance(res, dict) and not res.get("error"):
            res["concentration_flag"] = concentration_flag
            res["sector_concentration_flag"] = sector_concentration_flag
            if anomaly_context:
                res["anomaly_context"] = anomaly_context
        return res

    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error diagnosing stock with LLM: {e}")
        raise HTTPException(status_code=500, detail=f"AI診断の実行中にエラーが発生しました: {str(e)}")


class ProfitTakingLLMRequest(BaseModel):
    code: str
    force: bool = False


@app.post("/api/ai-diagnosis/profit-taking")
async def diagnose_profit_taking_with_llm(req: ProfitTakingLLMRequest):
    """利確・銘柄入替検討リストの銘柄に対する AI 利確診断を実行 (#281)"""
    try:
        code = req.code
        all_assets, metadata = await _get_processed_asset_data(force=False)
        
        exchange_rates = {"JPY": 1.0}
        try:
            usd_jpy_rate = await asyncio.to_thread(scraper.get_exchange_rate, 'USDJPY=X')
            if usd_jpy_rate:
                exchange_rates["USD"] = usd_jpy_rate
        except Exception as ex_err:
            logger.warning(f"Failed to fetch USDJPY exchange rate: {ex_err}")

        target_item = None
        for asset in all_assets:
            if "error" in asset or not asset.get("holdings"):
                continue
            if asset.get("code") == code:
                for holding in asset["holdings"]:
                    calculated_holding_data = portfolio_manager.calculate_holding_values(
                        asset, holding, exchange_rates, TAX_CONFIG
                    )
                    h_detail = {**asset, **calculated_holding_data}
                    if target_item is None:
                        target_item = {
                            "code": code,
                            "name": h_detail.get("name"),
                            "industry": h_detail.get("industry", "未設定・不明"),
                            "asset_type": h_detail.get("asset_type", "jp_stock"),
                            "price": h_detail.get("price"),
                            "per": h_detail.get("per"),
                            "pbr": h_detail.get("pbr"),
                            "roe": h_detail.get("roe"),
                            "doe": h_detail.get("doe"),
                            "consecutive_increase_years": h_detail.get("consecutive_increase_years"),
                            "eps": h_detail.get("eps"),
                            "market_cap": h_detail.get("market_cap"),
                            "payout_ratio": h_detail.get("payout_ratio"),
                            "quantity": h_detail.get("quantity", 0) or 0,
                            "market_value": h_detail.get("market_value", 0.0) or 0.0,
                            "profit_loss": h_detail.get("profit_loss", 0.0) or 0.0,
                            "estimated_annual_dividend": h_detail.get("estimated_annual_dividend", 0.0) or 0.0,
                        }
                    else:
                        target_item["quantity"] = (target_item.get("quantity") or 0) + (h_detail.get("quantity") or 0)
                        target_item["market_value"] = (target_item.get("market_value") or 0.0) + (h_detail.get("market_value") or 0.0)
                        target_item["profit_loss"] = (target_item.get("profit_loss") or 0.0) + (h_detail.get("profit_loss") or 0.0)
                        target_item["estimated_annual_dividend"] = (target_item.get("estimated_annual_dividend") or 0.0) + (h_detail.get("estimated_annual_dividend") or 0.0)

        if not target_item:
            raw_portfolio = portfolio_manager.load_portfolio()
            for asset in raw_portfolio:
                if asset.get("code") == code:
                    target_item = {
                        "code": code,
                        "name": asset.get("name"),
                        "industry": asset.get("industry", "未設定・不明"),
                        "asset_type": asset.get("asset_type", "jp_stock"),
                        "doe": asset.get("doe"),
                        "consecutive_increase_years": asset.get("consecutive_increase_years"),
                        "quantity": 0,
                        "market_value": 0.0,
                        "profit_loss": 0.0,
                        "estimated_annual_dividend": 0.0,
                    }
                    for holding in asset.get("holdings", []):
                        target_item["quantity"] += holding.get("quantity", 0) or 0

        if not target_item:
            raise HTTPException(status_code=400, detail=f"保有銘柄 {code} のデータが見つかりませんでした。")
        
        pl = target_item.get("profit_loss", 0.0)
        div = target_item.get("estimated_annual_dividend", 0.0)
        mv = target_item.get("market_value", 0.0)
        
        if isinstance(pl, (int, float)) and isinstance(div, (int, float)) and pl > 0 and div > 0:
            pt_signal = portfolio_manager.calculate_profit_taking_signal(pl, div)
            if pt_signal:
                target_item["dividend_years_ratio"] = pt_signal["dividend_years_ratio"]
                target_item["profit_taking_badge"] = pt_signal
        
        if isinstance(mv, (int, float)) and mv > 0 and isinstance(div, (int, float)) and div > 0:
            target_item["dividend_yield"] = round((div / mv) * 100, 2)
        else:
            target_item["dividend_yield"] = "N/A"
            
        res = llm_service_instance.diagnose_profit_taking(target_item, force=req.force)
        return res
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error in diagnose_profit_taking_with_llm for {req.code}: {e}")
        raise HTTPException(status_code=500, detail=f"利確AI診断の実行中にエラーが発生しました: {str(e)}")


def _calculate_rebound_bias(cur_p: float, high_p: float, low_p: float, code: str, levels: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    フィボナッチ節目・移動平均線・RSI・直近モメンタムを複合評価し、
    テクニカル反発強度（リバウンド優位度）、上下目処、リスクリワード比を算出する (#393)
    """
    diff = high_p - low_p
    if cur_p <= 0 or diff <= 0:
        return {
            "rebound_probability": 50,
            "fall_probability": 50,
            "bias_label": "中立・攻防 (Neutral)",
            "factors": [{"name": "現在値取得待ち", "points": "0%", "type": "neutral", "emoji": "⏳"}],
            "upper_target": {"name": "上値目処", "price": high_p, "diff_pct": 0.0},
            "lower_target": {"name": "下値目処", "price": low_p, "diff_pct": 0.0},
            "risk_reward_ratio": 1.0,
            "risk_reward_label": "ほぼ中立 (Balanced)",
            "rsi14": 50.0,
            "ma25": None,
            "ma75": None,
            "ma200": None
        }

    # 1. 履歴データの取得と移動平均線・RSIの算出
    histories = []
    try:
        histories = history_manager.get_historical_data_for_analysis(code, limit=300)
    except Exception as e:
        logger.warning(f"Failed to fetch historical data for {code} rebound bias: {e}")

    history_prices = []
    for h in histories:
        try:
            p = float(str(h.get("closePrice") or h.get("price") or h.get("close") or 0).replace(',', ''))
            if p > 0: history_prices.append(p)
        except (ValueError, TypeError): pass

    combined_prices = [cur_p] + history_prices if cur_p > 0 else history_prices

    def _calc_ma(prices: List[float], window: int) -> Optional[float]:
        if len(prices) >= window:
            return round(sum(prices[:window]) / window, 2)
        return None

    ma25 = _calc_ma(combined_prices, 25)
    ma75 = _calc_ma(combined_prices, 75)
    ma200 = _calc_ma(combined_prices, 200)

    # RSI(14) 算出 (欠損時は 50.0 中立)
    rsi14 = 50.0
    if len(combined_prices) >= 15:
        try:
            # combined_prices は [cur_p, p_1, p_2, ...] (新しい順)
            p_slice = combined_prices[:15]
            p_asc = list(reversed(p_slice))
            diffs = [p_asc[i+1] - p_asc[i] for i in range(14)]
            up = sum(d for d in diffs if d > 0)
            down = sum(-d for d in diffs if d < 0)
            if up + down > 0:
                rsi14 = round((up / (up + down)) * 100.0, 1)
        except Exception as e:
            logger.warning(f"Failed to calculate RSI for {code}: {e}")

    # 2. 4因子加減点スコアリング (初期値: 中立 50%)
    score = 50.0
    factors = []

    # 因子①: フィボナッチ節目支持力 (最大 ±20pt)
    # 現在値に最も近い節目レベルを探索
    sorted_levels = sorted(levels, key=lambda l: abs(cur_p - l["price"]))
    closest_lvl = sorted_levels[0] if sorted_levels else None
    if closest_lvl:
        lvl_val = closest_lvl.get("level", 0.0)
        lvl_price = closest_lvl.get("price", cur_p)
        diff_pct = abs(cur_p - lvl_price) / lvl_price * 100.0 if lvl_price > 0 else 999.0

        if lvl_val in [38.2, 50.0, 61.8] and diff_pct <= 1.8:
            pts = 20 if lvl_val == 61.8 else 15
            score += pts
            factors.append({
                "name": f"{closest_lvl['name']}節目近傍サポート (乖離{diff_pct:.1f}%)",
                "points": f"+{pts}%",
                "type": "positive",
                "emoji": closest_lvl.get("emoji", "🎯")
            })
        elif lvl_val in [23.6, 76.4] and diff_pct <= 1.8:
            pts = 10
            score += pts
            factors.append({
                "name": f"{closest_lvl['name']}ライン接近 (乖離{diff_pct:.1f}%)",
                "points": f"+{pts}%",
                "type": "positive",
                "emoji": closest_lvl.get("emoji", "📉")
            })

    if cur_p < levels[-1]["price"]:
        score -= 20
        factors.append({
            "name": "直近3年最安値ブレイクダウン（底割れ）",
            "points": "-20%",
            "type": "negative",
            "emoji": "⚠️"
        })

    # 因子②: 移動平均線（75日/200日）重なり・支持力 (最大 ±15pt)
    if ma75 and abs(cur_p - ma75) / ma75 <= 0.018:
        score += 15
        factors.append({
            "name": f"75日移動平均線 ({ma75:,.0f}) 支持帯とコンバージェンス",
            "points": "+15%",
            "type": "positive",
            "emoji": "📈"
        })
    elif ma200 and abs(cur_p - ma200) / ma200 <= 0.018:
        score += 15
        factors.append({
            "name": f"200日移動平均線 ({ma200:,.0f}) 長期支持線と合致",
            "points": "+15%",
            "type": "positive",
            "emoji": "🛡️"
        })
    elif ma75 and cur_p < ma75 * 0.98 and ma25 and cur_p < ma25:
        score -= 10
        factors.append({
            "name": "25日線・75日線を下回り下落モメンタム優勢",
            "points": "-10%",
            "type": "negative",
            "emoji": "📉"
        })

    # 因子③: RSIオシレーター (最大 ±15pt)
    if rsi14 <= 30.0:
        score += 15
        factors.append({
            "name": f"RSI(14)が {rsi14:.1f} で売られすぎ圏（自律反発余地大）",
            "points": "+15%",
            "type": "positive",
            "emoji": "🟢"
        })
    elif rsi14 <= 42.0:
        score += 8
        factors.append({
            "name": f"RSI(14)が {rsi14:.1f} で押し目圏に接近",
            "points": "+8%",
            "type": "positive",
            "emoji": "🟢"
        })
    elif rsi14 >= 70.0:
        score -= 15
        factors.append({
            "name": f"RSI(14)が {rsi14:.1f} で買われすぎ過熱圏（反落警戒）",
            "points": "-15%",
            "type": "negative",
            "emoji": "⚠️"
        })
    elif rsi14 >= 60.0:
        score -= 5
        factors.append({
            "name": f"RSI(14)が {rsi14:.1f} でやや高値警戒圏",
            "points": "-5%",
            "type": "negative",
            "emoji": "🟡"
        })
    else:
        factors.append({
            "name": f"RSI(14)は {rsi14:.1f} で中立水準",
            "points": "±0%",
            "type": "neutral",
            "emoji": "⚖️"
        })

    # 因子④: 直近モメンタム (最大 ±10pt)
    if len(history_prices) >= 3:
        if cur_p > history_prices[0]:
            score += 10
            factors.append({
                "name": "前日比プラスまたは下ヒゲ反発サイン確認",
                "points": "+10%",
                "type": "positive",
                "emoji": "⚡"
            })
        elif cur_p < history_prices[0] < history_prices[1] < history_prices[2]:
            score -= 10
            factors.append({
                "name": "3日連続下落で短気モメンタム悪化中",
                "points": "-10%",
                "type": "negative",
                "emoji": "🌧️"
            })

    # 15% 〜 85% にクリッピング
    rebound_prob = int(round(max(15.0, min(85.0, score))))
    fall_prob = 100 - rebound_prob

    if rebound_prob >= 65:
        bias_label = "反転優位 (Strong Rebound Bias)"
    elif rebound_prob >= 55:
        bias_label = "やや反転優位 (Moderate Rebound Bias)"
    elif rebound_prob <= 35:
        bias_label = "続落警戒 (Strong Continuation Bias)"
    elif rebound_prob <= 45:
        bias_label = "やや続落警戒 (Moderate Continuation Bias)"
    else:
        bias_label = "中立・攻防 (Neutral / Pivot Range)"

    # 3. 上値・下値目処（ターゲット価格）の選定
    # levels は level 0.0 (最高値) 〜 100.0 (最安値) の順
    upper_target = None
    lower_target = None

    if cur_p >= levels[0]["price"]:
        # 青天井 (直近最高値超え)
        upper_target = {
            "name": "最高値ブレイク中 (新高値圏)",
            "price": round(high_p * 1.03, 2),
            "diff_pct": 3.0,
            "level": -1
        }
    else:
        # cur_p より価格が高い水準の中で、最も cur_p に近い水準
        candidates_upper = [l for l in levels if l["price"] > cur_p]
        if candidates_upper:
            target_l = candidates_upper[-1]
            diff_u = round((target_l["price"] - cur_p) / cur_p * 100.0, 2)
            upper_target = {
                "name": target_l["name"],
                "price": target_l["price"],
                "diff_pct": diff_u,
                "level": target_l["level"],
                "emoji": target_l.get("emoji", "🎯")
            }

    if cur_p <= levels[-1]["price"]:
        # 底割れ (直近最安値割れ)
        lower_target = {
            "name": "最安値下抜け (底値模索中)",
            "price": round(low_p * 0.97, 2),
            "diff_pct": -3.0,
            "level": 101
        }
    else:
        # cur_p より価格が低い水準の中で、最も cur_p に近い水準
        candidates_lower = [l for l in levels if l["price"] < cur_p]
        if candidates_lower:
            target_l = candidates_lower[0]
            diff_d = round((target_l["price"] - cur_p) / cur_p * 100.0, 2)
            lower_target = {
                "name": target_l["name"],
                "price": target_l["price"],
                "diff_pct": diff_d,
                "level": target_l["level"],
                "emoji": target_l.get("emoji", "🛡️")
            }

    # フォールバック
    if not upper_target:
        upper_target = {"name": levels[0]["name"], "price": levels[0]["price"], "diff_pct": 0.0, "level": 0.0}
    if not lower_target:
        lower_target = {"name": levels[-1]["name"], "price": levels[-1]["price"], "diff_pct": 0.0, "level": 100.0}

    # 4. リスクリワード比 (R/R比) 算出
    upside_yen = max(0.0, upper_target["price"] - cur_p)
    downside_yen = max(1.0, cur_p - lower_target["price"])  # ゼロ除算を物理的に排除
    rr_ratio = round(upside_yen / downside_yen, 2)

    if rr_ratio >= 1.5:
        rr_label = "押し目買い有利 (Favorable)"
    elif rr_ratio >= 1.0:
        rr_label = "ほぼ中立 (Balanced)"
    else:
        rr_label = "下値リスク先行 (Caution)"

    return {
        "rebound_probability": rebound_prob,
        "fall_probability": fall_prob,
        "bias_label": bias_label,
        "factors": factors,
        "upper_target": upper_target,
        "lower_target": lower_target,
        "risk_reward_ratio": rr_ratio,
        "risk_reward_label": rr_label,
        "rsi14": rsi14,
        "ma25": ma25,
        "ma75": ma75,
        "ma200": ma200
    }


def _calculate_market_fibonacci_data(high_p: float, low_p: float, cur_p: float, name: str, code: str, high_date: str = "直近3年", low_date: str = "直近3年") -> Dict[str, Any]:
    """高安値と現在値から全7段階のフィボナッチリトレースメント水準および現在地ゾーンを計算する (#231)"""
    diff = high_p - low_p
    levels_def = [
        {"level": 0.0, "name": "0.0% (最高値)", "emoji": "🔴", "ratio": 0.0, "meaning": "直近3年間の最高値圏（強力なレジスタンス）"},
        {"level": 23.6, "name": "23.6% 戻し", "emoji": "📉", "ratio": 0.236, "meaning": "強い上昇トレンドにおける最初の押し目候補"},
        {"level": 38.2, "name": "38.2% 戻し", "emoji": "🎯", "ratio": 0.382, "meaning": "一般的な押し目の目安（重要ライン）"},
        {"level": 50.0, "name": "50.0% 戻し", "emoji": "⚖️", "ratio": 0.500, "meaning": "半値戻し（心理的節目ライン）"},
        {"level": 61.8, "name": "61.8% 戻し", "emoji": "🛡️", "ratio": 0.618, "meaning": "黄金比率（トレンド維持の最終防衛ライン）"},
        {"level": 76.4, "name": "76.4% 戻し", "emoji": "⚠️", "ratio": 0.764, "meaning": "深い調整・トレンド転換の警戒ライン"},
        {"level": 100.0, "name": "100.0% (最安値)", "emoji": "🟢", "ratio": 1.000, "meaning": "直近3年間の最安値圏（強力なサポート）"}
    ]

    calculated_levels = []
    for l in levels_def:
        price = high_p - (diff * l["ratio"])
        calculated_levels.append({
            "level": l["level"],
            "name": l["name"],
            "emoji": l["emoji"],
            "price": round(price, 2),
            "meaning": l["meaning"]
        })

    # 現在地ゾーンの判定
    zone_label = "到達確認中"
    if cur_p > 0 and diff > 0:
        if cur_p >= calculated_levels[0]["price"]:
            zone_label = "🔴 最高値超え・最高値圏"
        elif cur_p >= calculated_levels[1]["price"]:
            zone_label = "📉 0.0% 〜 23.6% (高値圏)"
        elif cur_p >= calculated_levels[2]["price"]:
            zone_label = "🎯 23.6% 〜 38.2% (浅い押し目)"
        elif cur_p >= calculated_levels[3]["price"]:
            zone_label = "⚖️ 38.2% 〜 50.0% (標準押し目)"
        elif cur_p >= calculated_levels[4]["price"]:
            zone_label = "🛡️ 50.0% 〜 61.8% (半値〜黄金比)"
        elif cur_p >= calculated_levels[5]["price"]:
            zone_label = "⚠️ 61.8% 〜 76.4% (深押し調整圏)"
        elif cur_p >= calculated_levels[6]["price"]:
            zone_label = "⚠️ 76.4% 〜 100.0% (安値警戒圏)"
        else:
            zone_label = "🟢 最安値下抜け・底値圏"

    rebound_bias = _calculate_rebound_bias(cur_p, high_p, low_p, code, calculated_levels)

    return {
        "name": name,
        "code": code,
        "current_price": round(cur_p, 2) if cur_p > 0 else 0.0,
        "high_price": round(high_p, 2),
        "high_date": high_date,
        "low_price": round(low_p, 2),
        "low_date": low_date,
        "current_zone": zone_label,
        "levels": calculated_levels,
        "rebound_bias": rebound_bias
    }


@app.get("/api/market/fibonacci")
def get_market_fibonacci():
    """日経平均株価・TOPIXの直近3年高安値に基づく全7段階フィボナッチ水準を取得する (#231)"""
    try:
        # 現在値の取得
        idx_scraper = scraper.get_scraper("market_index")
        n225_raw = idx_scraper.fetch_data("998407.O") or {}
        topix_raw = idx_scraper.fetch_data("998405.T") or {}

        def _safe_float(v):
            try: return float(str(v).replace(',', ''))
            except: return 0.0

        n225_cur = _safe_float(n225_raw.get("price", 0))
        topix_cur = _safe_float(topix_raw.get("price", 0))

        # highlight_rules.json から基準高安値設定を取得
        fib_rules = get_config("fibonacci_indices", {})
        n225_rule = fib_rules.get("nikkei225", {})
        topix_rule = fib_rules.get("topix", {})

        n225_high = float(n225_rule.get("high_price", 72353.00))
        n225_low = float(n225_rule.get("low_price", 30500.29))
        n225_hdate = str(n225_rule.get("high_date", "2026年6月"))
        n225_ldate = str(n225_rule.get("low_date", "2023年10月"))
        n225_comm = str(n225_rule.get("ai_commentary", "日経平均株価は直近3年間の高安値を基準に、38.2%〜50.0%戻し圏が主要なサポートゾーンとして機能しています。"))

        topix_high = float(topix_rule.get("high_price", 4101.96))
        topix_low = float(topix_rule.get("low_price", 2217.10))
        topix_hdate = str(topix_rule.get("high_date", "2026年7月"))
        topix_ldate = str(topix_rule.get("low_date", "2023年10月"))
        topix_comm = str(topix_rule.get("ai_commentary", "TOPIXは38.2%戻しライン付近での押し目形成が意識され、堅調な下値支持線として機能しています。"))

        # 動的二重保護 (現在値が最高値を突破または最安値を下回っている場合の動的繰り上げ/繰り下げ)
        now_m_str = datetime.now().strftime("%Y年%m月")
        if n225_cur > 0:
            if n225_cur > n225_high:
                n225_high = n225_cur
                n225_hdate = now_m_str
            if 0 < n225_cur < n225_low:
                n225_low = n225_cur
                n225_ldate = now_m_str

        if topix_cur > 0:
            if topix_cur > topix_high:
                topix_high = topix_cur
                topix_hdate = now_m_str
            if 0 < topix_cur < topix_low:
                topix_low = topix_cur
                topix_ldate = now_m_str

        n225_data = _calculate_market_fibonacci_data(n225_high, n225_low, n225_cur, "日経平均株価", "998407.O", n225_hdate, n225_ldate)
        topix_data = _calculate_market_fibonacci_data(topix_high, topix_low, topix_cur, "TOPIX", "998405.T", topix_hdate, topix_ldate)

        # 解説テキストの組み立てと重複排除サニタイズ (#389)
        def _clean_comm(text: str, prefix: str) -> str:
            text = text.strip()
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
            return text

        cleaned_n225 = _clean_comm(n225_comm, "【日経平均】")
        cleaned_topix = _clean_comm(topix_comm, "【TOPIX】")

        if not cleaned_n225 and not cleaned_topix:
            combined_comm = "直近3年間の高安値を基準としたフィボナッチ水準を分析しました。"
        elif cleaned_n225 and not cleaned_topix:
            combined_comm = f"【日経平均】{cleaned_n225}"
        elif cleaned_topix and not cleaned_n225:
            combined_comm = f"【TOPIX】{cleaned_topix}"
        elif cleaned_n225 == cleaned_topix:
            # 同一文章が重複保存されていた場合は2回繰り返さず単一で表示
            combined_comm = cleaned_n225
        else:
            combined_comm = f"【日経平均】{cleaned_n225}\n\n【TOPIX】{cleaned_topix}"

        n225_data["ai_commentary"] = cleaned_n225
        topix_data["ai_commentary"] = cleaned_topix

        n225_data["rebound_scenario"] = str(n225_rule.get("rebound_scenario", ""))
        n225_data["continuation_scenario"] = str(n225_rule.get("continuation_scenario", ""))
        topix_data["rebound_scenario"] = str(topix_rule.get("rebound_scenario", ""))
        topix_data["continuation_scenario"] = str(topix_rule.get("continuation_scenario", ""))

        return {
            "error": False,
            "updated_at": str(n225_rule.get("updated_at", "2026-08-27")),
            "n225": n225_data,
            "topix": topix_data,
            "commentary": combined_comm
        }
    except Exception as e:
        logger.error(f"Error in get_market_fibonacci: {e}")
        raise HTTPException(status_code=500, detail=f"市場フィボナッチデータの取得に失敗しました: {str(e)}")


@app.post("/api/market/fibonacci/refresh")
def refresh_market_fibonacci():
    """Gemini AIを起動して直近3年間の日経平均・TOPIX高安値を最新化し設定保存する (#231)"""
    try:
        idx_scraper = scraper.get_scraper("market_index")
        n225_raw = idx_scraper.fetch_data("998407.O") or {}
        topix_raw = idx_scraper.fetch_data("998405.T") or {}

        def _safe_float(v):
            try: return float(str(v).replace(',', ''))
            except: return 0.0

        n225_cur = _safe_float(n225_raw.get("price", 0))
        topix_cur = _safe_float(topix_raw.get("price", 0))

        # テクニカル反発強度・目処の事前推計 (#393)
        fib_rules_pre = get_config("fibonacci_indices", {})
        n225_rule_pre = fib_rules_pre.get("nikkei225", {})
        topix_rule_pre = fib_rules_pre.get("topix", {})

        n225_pre = _calculate_market_fibonacci_data(
            float(n225_rule_pre.get("high_price", 72353.0)),
            float(n225_rule_pre.get("low_price", 30500.29)),
            n225_cur, "日経平均株価", "998407.O"
        )
        topix_pre = _calculate_market_fibonacci_data(
            float(topix_rule_pre.get("high_price", 4101.96)),
            float(topix_rule_pre.get("low_price", 2217.10)),
            topix_cur, "TOPIX", "998405.T"
        )

        llm_res = llm_service_instance.fetch_market_fibonacci_llm(
            n225_cur, topix_cur,
            n225_bias=n225_pre.get("rebound_bias"),
            topix_bias=topix_pre.get("rebound_bias")
        )
        if llm_res.get("error"):
            msg = llm_res.get("message", "AIからの応答取得に失敗しました")
            if msg == "NO_API_KEY":
                raise HTTPException(status_code=400, detail="Gemini APIキーが未設定です。設定画面からキーを入力してください。")
            raise HTTPException(status_code=500, detail=f"Gemini AI 最新化エラー: {msg}")

        # リアルタイム現在値による最終比較・繰り上げ/繰り下げ補正 (双方向ガード)
        now_month_str = datetime.now().strftime("%Y年%m月")
        for key, cur_p in [("n225", n225_cur), ("topix", topix_cur)]:
            high_p = float(llm_res[key]["high_price"])
            low_p = float(llm_res[key]["low_price"])
            high_d = str(llm_res[key]["high_date"])
            low_d = str(llm_res[key]["low_date"])

            if cur_p > 0 and cur_p > high_p:
                high_p = cur_p
                high_d = now_month_str

            if 0 < cur_p < low_p:
                low_p = cur_p
                low_d = now_month_str

            llm_res[key]["high_price"] = round(high_p, 2)
            llm_res[key]["high_date"] = high_d
            llm_res[key]["low_price"] = round(low_p, 2)
            llm_res[key]["low_date"] = low_d

        # highlight_rules.json をアトミック更新
        rules_path = "highlight_rules.json"
        rules_data = {}
        if os.path.exists(rules_path):
            try:
                with open(rules_path, "r", encoding="utf-8") as f:
                    rules_data = json.load(f)
            except: pass

        today_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # 指数別の固有解説を取得（旧形式や欠落時は market_commentary へフォールバック #389）
        n225_commentary = (
            llm_res.get("n225", {}).get("commentary")
            or llm_res.get("market_commentary", "")
        )
        topix_commentary = (
            llm_res.get("topix", {}).get("commentary")
            or llm_res.get("market_commentary", "")
        )

        rules_data["fibonacci_indices"] = {
            "nikkei225": {
                "name": "日経平均株価",
                "code": "998407.O",
                "high_price": llm_res["n225"]["high_price"],
                "high_date": llm_res["n225"]["high_date"],
                "low_price": llm_res["n225"]["low_price"],
                "low_date": llm_res["n225"]["low_date"],
                "updated_at": today_str,
                "ai_commentary": n225_commentary,
                "rebound_scenario": llm_res.get("n225", {}).get("rebound_scenario", ""),
                "continuation_scenario": llm_res.get("n225", {}).get("continuation_scenario", "")
            },
            "topix": {
                "name": "TOPIX",
                "code": "998405.T",
                "high_price": llm_res["topix"]["high_price"],
                "high_date": llm_res["topix"]["high_date"],
                "low_price": llm_res["topix"]["low_price"],
                "low_date": llm_res["topix"]["low_date"],
                "updated_at": today_str,
                "ai_commentary": topix_commentary,
                "rebound_scenario": llm_res.get("topix", {}).get("rebound_scenario", ""),
                "continuation_scenario": llm_res.get("topix", {}).get("continuation_scenario", "")
            }
        }

        # アトミック保存 (一時ファイル + os.replace + クリーンアップ)
        target_dir = os.path.dirname(os.path.abspath(rules_path))
        temp_name = None
        try:
            with tempfile.NamedTemporaryFile("w", dir=target_dir, delete=False, encoding="utf-8") as tf:
                json.dump(rules_data, tf, indent=2, ensure_ascii=False)
                temp_name = tf.name
            os.replace(temp_name, rules_path)
            temp_name = None
        finally:
            if temp_name and os.path.exists(temp_name):
                try: os.remove(temp_name)
                except: pass

        # メモリ上の HIGHLIGHT_RULES も更新
        global HIGHLIGHT_RULES
        HIGHLIGHT_RULES["fibonacci_indices"] = rules_data["fibonacci_indices"]

        # 最新データで計算して返却
        return get_market_fibonacci()
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error in refresh_market_fibonacci: {e}")
        raise HTTPException(status_code=500, detail=f"市場フィボナッチデータの最新化に失敗しました: {str(e)}")


class AnomalyLLMRequest(BaseModel):
    month: Optional[int] = None
    force: bool = False


def _load_anomaly_rules_data() -> Dict[str, Any]:
    """data/anomaly_rules.json を読み込む内部ヘルパー"""
    anomalies_file = os.path.join(os.path.dirname(__file__), "data", "anomaly_rules.json")
    if os.path.exists(anomalies_file):
        try:
            with open(anomalies_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as fe:
            logger.error(f"Failed to read anomaly_rules.json: {fe}")
    return {}


def _resolve_anomaly_stance(score: int) -> Dict[str, Any]:
    """購入おすすめ率 (0-100) に応じた投資スタンス・ラベル・方針・定量目安を返却する (#395, #397)"""
    if score >= 70:
        return {
            "stance": "active_buy",
            "stance_label": "🟢 積極買い・好機",
            "default_criteria": "市場の追い風が期待できる時期。成長株・主力株・高配当株まで幅広い新規投資が有効。",
            "default_metrics": ["PER 20倍以下", "ROE 10%以上", "利回り 3.0%以上"]
        }
    elif score >= 45:
        return {
            "stance": "selective_dip",
            "stance_label": "🟡 厳選・押し目買い",
            "default_criteria": "方向感が交錯しやすい時期。業績裏付けのある好決算銘柄や高配当株の押し目のみを厳選狙い。",
            "default_metrics": ["PER 15倍以下", "PBR 1.2倍以下", "ROE 10%以上"]
        }
    else:
        return {
            "stance": "cautious_defense",
            "stance_label": "🔴 購入控えめ・厳選ディフェンス",
            "default_criteria": "警戒度が高い時期。新規買いは控えめとし、将来性あり×直近業績好調の割安株のみを厳選（キャッシュ厚め維持）。",
            "default_metrics": ["PER 12倍以下", "PBR 1.0倍以下", "ROE 10%以上", "利回り 3.5%以上"]
        }


def _get_n225_momentum_snapshot() -> Dict[str, Any]:
    """
    DBキャッシュから日経平均(998407.O)の直近価格・前日比・MA75乖離を軽量取得する (#395)。
    外部通信は一切行わず、欠損・件数不足時は安全な空/Noneを返す。
    """
    try:
        histories = history_manager.get_historical_data_for_analysis("998407.O", limit=80) or []
    except Exception as e:
        logger.warning(f"Failed to load 998407.O history for anomaly recommendation: {e}")
        return {}

    prices: List[float] = []
    for h in histories:
        try:
            raw_val = h.get("closePrice") or h.get("price") or h.get("close")
            if raw_val in (None, "", "N/A", "--", "-"):
                continue
            p = float(str(raw_val).replace(",", ""))
            if p > 0:
                prices.append(p)
        except (ValueError, TypeError):
            continue

    if not prices:
        return {}

    cur_p = prices[0]
    chg_pct: Optional[float] = None
    if len(prices) >= 2 and prices[1] > 0:
        chg_pct = round((cur_p - prices[1]) / prices[1] * 100.0, 2)

    ma75: Optional[float] = None
    ma75_diff_pct: Optional[float] = None
    if len(prices) >= 75:
        ma75 = round(sum(prices[:75]) / 75.0, 2)
        if ma75 > 0:
            ma75_diff_pct = round((cur_p - ma75) / ma75 * 100.0, 2)

    return {
        "price": cur_p,
        "change_pct": chg_pct,
        "ma75": ma75,
        "ma75_diff_pct": ma75_diff_pct
    }


def _calculate_anomaly_buy_recommendation(
    month_info: Dict[str, Any],
    is_current_month: bool = False,
    anomaly_context: Optional[Dict[str, Any]] = None,
    market_snapshot: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    該当月の「購入おすすめ率 (10%〜95%)」と投資スタンス・銘柄選別方針を算出する (#395)。
    当月の場合のみ日柄・市場モメンタムのリアルタイム定量補正を加える。
    """
    try:
        base_score = int(month_info.get("base_buy_score", 50))
    except (ValueError, TypeError):
        base_score = 50
    base_score = max(10, min(95, base_score))

    factors = [
        {
            "label": "季節性・アノマリー基準",
            "impact": base_score,
            "impact_str": f"基準 {base_score}%",
            "type": "base"
        }
    ]

    score = float(base_score)

    if is_current_month:
        # 1. 日柄・需給補正
        if anomaly_context:
            if anomaly_context.get("is_major_sq"):
                score -= 5
                factors.append({
                    "label": "メジャーSQ週 (先物乱高下警戒)",
                    "impact": -5,
                    "impact_str": "-5%",
                    "type": "negative"
                })
            elif anomaly_context.get("is_sq_week"):
                score -= 3
                factors.append({
                    "label": "オプションSQ週 (需給波乱注意)",
                    "impact": -3,
                    "impact_str": "-3%",
                    "type": "negative"
                })

        # 2. 市場モメンタム補正 (DBキャッシュのN225)
        snap = market_snapshot if market_snapshot is not None else _get_n225_momentum_snapshot()
        if snap:
            chg_pct = snap.get("change_pct")
            if chg_pct is not None and chg_pct <= -2.0:
                score -= 10
                factors.append({
                    "label": f"日経平均急落警戒 (前日比 {chg_pct:+.1f}%)",
                    "impact": -10,
                    "impact_str": "-10%",
                    "type": "negative"
                })

            ma75_diff = snap.get("ma75_diff_pct")
            if ma75_diff is not None:
                if ma75_diff < 0:
                    score -= 5
                    factors.append({
                        "label": f"日経平均が75日線下回り ({ma75_diff:+.1f}%)",
                        "impact": -5,
                        "impact_str": "-5%",
                        "type": "negative"
                    })
                elif ma75_diff >= 0:
                    score += 5
                    factors.append({
                        "label": f"日経平均が75日線上維持 ({ma75_diff:+.1f}%)",
                        "impact": 5,
                        "impact_str": "+5%",
                        "type": "positive"
                    })

    final_score = int(round(max(10.0, min(95.0, score))))
    base_stance = _resolve_anomaly_stance(base_score)["stance"]
    stance_info = _resolve_anomaly_stance(final_score)
    final_stance = stance_info["stance"]

    raw_metrics = month_info.get("target_metrics")
    month_metrics = [str(m).strip() for m in raw_metrics if str(m).strip()] if isinstance(raw_metrics, list) else []

    if is_current_month and final_stance == "cautious_defense" and base_stance != "cautious_defense":
        # リアルタイム悪化でディフェンスへ転落した場合は方針文と指標の両方を厳格基準へ統一 (#397)
        target_criteria = stance_info["default_criteria"]
        target_metrics = list(stance_info["default_metrics"])
    else:
        target_criteria = str(month_info.get("target_criteria") or stance_info["default_criteria"])
        target_metrics = month_metrics if month_metrics else list(stance_info["default_metrics"])

    return {
        "base_score": base_score,
        "score": final_score,
        "is_realtime_adjusted": is_current_month,
        "stance": final_stance,
        "stance_label": stance_info["stance_label"],
        "target_criteria": target_criteria,
        "target_metrics": target_metrics,
        "factors": factors
    }


@app.get("/api/anomalies")
def get_market_anomalies():
    """1月〜12月の月別アノマリー、購入おすすめ率、および相場格言データを返却する API (#298, #395)"""
    try:
        now_jst = history_manager.get_now_jst()
        current_m = now_jst.month
        data = _load_anomaly_rules_data()

        raw_monthly_map = data.get("monthly_anomalies", {})
        proverbs = data.get("market_proverbs", [])

        anomaly_context = _build_current_anomaly_context(dt=now_jst, monthly_map=raw_monthly_map)
        market_snapshot = _get_n225_momentum_snapshot()

        enriched_monthly_map: Dict[str, Any] = {}
        for k, item in raw_monthly_map.items():
            if not isinstance(item, dict):
                continue
            item_copy = dict(item)
            try:
                m_num = int(item_copy.get("month", k))
            except (ValueError, TypeError):
                m_num = 0
            is_cur = (m_num == current_m)
            item_copy["buy_recommendation"] = _calculate_anomaly_buy_recommendation(
                item_copy,
                is_current_month=is_cur,
                anomaly_context=anomaly_context if is_cur else None,
                market_snapshot=market_snapshot if is_cur else None
            )
            enriched_monthly_map[str(k)] = item_copy

        return {
            "error": False,
            "current_month": current_m,
            "monthly_anomalies": enriched_monthly_map,
            "market_proverbs": proverbs
        }
    except Exception as e:
        logger.error(f"Error in get_market_anomalies: {e}")
        raise HTTPException(status_code=500, detail=f"アノマリーデータの取得に失敗しました: {str(e)}")


@app.post("/api/ai-diagnosis/anomaly")
def diagnose_market_anomaly(req: AnomalyLLMRequest):
    """指定月（未指定時は現在月）のアノマリーに対する Gemini AI 診断ワンポイント解説を生成 (#298, #395)"""
    try:
        now_jst = history_manager.get_now_jst()
        current_m = now_jst.month
        target_month = req.month if req.month and 1 <= req.month <= 12 else current_m

        anomalies_res = get_market_anomalies()
        monthly_map = anomalies_res.get("monthly_anomalies", {})
        target_info = monthly_map.get(str(target_month)) or monthly_map.get(target_month) or {
            "month": target_month,
            "title": f"{target_month}月のアノマリー",
            "summary": "季節的傾向と市場動向",
            "risk_level": "medium",
            "reasons": ["季節的な需給要因"],
            "actions": "慎重なポートフォリオ管理"
        }

        market_context = None
        news_headlines = None
        if target_month == current_m:
            # 当月の場合のみ最新市況ニュース（30分キャッシュ活用）と市場環境をコンテキストとして渡す (#395)
            try:
                news_headlines = scraper.fetch_market_news_headlines(10, force=False)
            except Exception as ne:
                logger.warning(f"Failed to fetch news headlines for anomaly AI: {ne}")
                news_headlines = []
            market_context = _get_n225_momentum_snapshot()

        res = llm_service_instance.diagnose_anomaly(
            month=target_month,
            anomaly_info=target_info,
            force=req.force,
            market_context=market_context,
            news_headlines=news_headlines
        )
        return res
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error in diagnose_market_anomaly: {e}")
        raise HTTPException(status_code=500, detail=f"アノマリーAI診断の実行に失敗しました: {str(e)}")


def _build_current_anomaly_context(
    dt: Optional[datetime] = None,
    monthly_map: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    現在日時（JST基準）に基づき、当月の月次アノマリーおよび日柄・需給特性
    （旬、五十日、SQ週、月末月初）のコンテキストを構築する (#363)。
    """
    if dt is None:
        dt = history_manager.get_now_jst()

    month = dt.month
    day = dt.day

    # 1. 月次アノマリーデータの取得 (無限再帰防止のため直接ファイルロードまたは引数使用)
    if monthly_map is None:
        try:
            data = _load_anomaly_rules_data()
            monthly_map = data.get("monthly_anomalies", {})
        except Exception as e:
            logger.warning(f"Failed to fetch anomalies for context: {e}")
            monthly_map = {}

    month_info = monthly_map.get(str(month)) or monthly_map.get(month) or {}

    # 2. 旬の判定
    if day <= 10:
        period = "上旬"
    elif day <= 20:
        period = "中旬"
    else:
        period = "下旬"

    # 3. 五十日判定 (5, 10, 15, 20, 25, 30日)
    is_gotobi = (day % 5 == 0) and (day <= 30)

    # 4. SQ週判定（第2金曜日の週: 月曜日〜金曜日）
    first_day = datetime(dt.year, month, 1)
    days_to_first_friday = (4 - first_day.weekday()) % 7
    first_friday_day = 1 + days_to_first_friday
    second_friday_day = first_friday_day + 7

    sq_week_start = second_friday_day - 4
    sq_week_end = second_friday_day
    is_sq_week = (sq_week_start <= day <= sq_week_end)
    is_major_sq = is_sq_week and (month in [3, 6, 9, 12])

    # 5. 月末月初フロー判定（27日以降または1日〜2日）
    is_month_turn = (day >= 27) or (day <= 2)

    # 特性タグの生成
    tags = [f"{month}月{period}"]
    if is_major_sq:
        tags.append("⚡ メジャーSQ週 (先物乱高下注意)")
    elif is_sq_week:
        tags.append("📊 オプションSQ週")
    if is_month_turn:
        tags.append("🔄 月末月初需給フロー")
    if is_gotobi:
        tags.append("💴 五十日 (仲値フロー)")

    return {
        "month": month,
        "day": day,
        "period": period,
        "tags": tags,
        "is_major_sq": is_major_sq,
        "is_sq_week": is_sq_week,
        "is_month_turn": is_month_turn,
        "is_gotobi": is_gotobi,
        "title": month_info.get("title", f"{month}月のアノマリー"),
        "summary": month_info.get("summary", ""),
        "trend_direction": month_info.get("trend_direction", "neutral"),
        "risk_level": month_info.get("risk_level", "medium"),
        "reasons": month_info.get("reasons", []),
        "actions": month_info.get("actions", "")
    }


class FilteredRecommendationRequest(BaseModel):
    filtered_codes: List[str]
    asset_type: str = "jp_stock"
    preset_name: Optional[str] = None
    force: bool = False


@app.post("/api/ai-diagnosis/filtered-recommendations")
async def get_filtered_recommendations(req: FilteredRecommendationRequest):
    """絞り込み銘柄リストからユーザーの投資方針に合わせた購入推奨 Top 5 を Gemini AI で診断 (#313)"""
    try:
        if not req.filtered_codes:
            raise HTTPException(status_code=400, detail="絞り込まれた銘柄コードリストが空です。")

        # 処理済み銘柄データおよびサマリーを取得
        all_data, summary = await _get_processed_asset_data()

        # ドル円為替レート詳細の取得（米国株の円換算およびAIプロンプト用）
        usd_jpy_detail = None
        try:
            usd_jpy_detail = await asyncio.to_thread(scraper.get_exchange_rate_detail, "USDJPY=X")
        except Exception as fe:
            logger.warning(f"Failed to fetch exchange rate detail for AI recommendation: {fe}")

        usd_jpy_rate: Optional[float] = None
        if isinstance(usd_jpy_detail, dict) and usd_jpy_detail.get("rate"):
            try:
                usd_jpy_rate = float(usd_jpy_detail["rate"])
            except (ValueError, TypeError):
                usd_jpy_rate = None
        if usd_jpy_rate is None:
            has_us_holding = any(
                (a.get("asset_type") == "us_stock" or a.get("currency") == "USD") and a.get("holdings")
                for a in all_data
            )
            if has_us_holding:
                usd_jpy_rate = await _get_usd_jpy_rate_safe()

        # ポートフォリオ全体の年間配当総額・総評価額(円)・業種別評価額を集計 (#316, #399, #405)
        total_annual_div = 0.0
        total_mv = 0.0
        sector_mv_map: Dict[str, float] = {}
        for item in all_data:
            holdings = item.get("holdings", [])
            qty = 0.0
            for h in holdings:
                qty += float(h.get("quantity", 0) or 0)
            raw_ann_div = item.get("annual_dividend", 0)
            ann_div = 0.0
            if raw_ann_div not in (None, 'N/A', '--', ''):
                try:
                    ann_div = float(str(raw_ann_div).replace(',', ''))
                except (ValueError, TypeError):
                    ann_div = 0.0
            item["holding_quantity"] = qty
            item["est_annual_div_total"] = qty * ann_div
            total_annual_div += item["est_annual_div_total"]

            mv = _calc_asset_holding_market_value_jpy(item, holdings, usd_jpy_rate)
            item["holding_market_value"] = mv if mv is not None else 0.0
            total_mv += item["holding_market_value"]

            sec_name = _resolve_asset_sector(item)
            item["sector_name"] = sec_name
            if item["holding_market_value"] > 0:
                sector_mv_map[sec_name] = sector_mv_map.get(sec_name, 0.0) + item["holding_market_value"]

        max_ratio_pct = policy_manager_instance.get_max_stock_allocation_pct()
        max_sector_pct = policy_manager_instance.get_max_sector_allocation_pct()
        for item in all_data:
            if total_annual_div > 0 and item.get("est_annual_div_total", 0) > 0:
                item["dividend_contribution"] = round((item["est_annual_div_total"] / total_annual_div) * 100, 2)
            else:
                item["dividend_contribution"] = 0.0

            unit_p = _calc_unit_price_jpy(item, usd_jpy_rate)
            c_flag = _build_concentration_flag(
                item.get("holding_market_value", 0.0),
                total_mv,
                max_ratio_pct,
                unit_price_jpy=unit_p,
                asset_type=item.get("asset_type", "jp_stock")
            )
            item["portfolio_weight_pct"] = c_flag["current_ratio_pct"]
            item["is_over_limit"] = c_flag["is_over_limit"]
            item["concentration_flag"] = c_flag

            sec_name = item.get("sector_name", "未分類")
            sec_flag = _build_sector_concentration_flag(
                sec_name,
                sector_mv_map.get(sec_name, 0.0),
                total_mv,
                max_sector_pct
            )
            item["sector_weight_pct"] = sec_flag["current_ratio_pct"]
            item["is_sector_over_limit"] = sec_flag["is_over_limit"]
            item["sector_concentration_flag"] = sec_flag

        target_assets = [a for a in all_data if str(a.get("code")) in req.filtered_codes]

        if not target_assets:
            raise HTTPException(status_code=400, detail="該当する銘柄データが見つかりませんでした。")

        # 個別銘柄診断基準 (DEFAULT_POLICY_PROMPT) を反映した多段事前ソート (#316)
        def get_sort_key(asset):
            # 1. 利回り階層 (Yield Tier: 3.5%以上はTier 3, 3.0-3.5%はTier 2, 3%未満はTier 1, 無配はTier 0)
            raw_y = asset.get("dividend_yield") or asset.get("yield") or 0.0
            try:
                y_val = float(str(raw_y).replace('%', '').replace(',', ''))
            except (ValueError, TypeError):
                y_val = 0.0

            if y_val >= 3.5:
                yield_tier = 3  # 最優先 (必須条件適合)
            elif y_val >= 3.0:
                yield_tier = 2  # 準優先
            elif y_val > 0.0:
                yield_tier = 1  # 低利回り
            else:
                yield_tier = 0  # 無配 (Avoid)

            # 2. 還元の盾ボーナス (DOE >= 3.5% または 連続増配 >= 5年)
            has_shield = 0
            raw_doe = asset.get("doe")
            try:
                doe_val = float(str(raw_doe).replace('%', '').replace(',', '')) if raw_doe not in (None, 'N/A', '--') else 0.0
            except (ValueError, TypeError):
                doe_val = 0.0
            consec_years = asset.get("consecutive_increase_years", 0) or 0
            if doe_val >= 3.5 or consec_years >= 5:
                has_shield = 1

            # 3. PBR過熱ペナルティ (PBR > 1.5倍 は過熱回避のため優先度を下げる)
            raw_pbr = asset.get("pbr")
            is_pbr_fair = 1
            try:
                pbr_val = float(str(raw_pbr).replace(',', '')) if raw_pbr not in (None, 'N/A', '--') else 1.0
                if pbr_val > 1.5:
                    is_pbr_fair = 0
            except (ValueError, TypeError):
                is_pbr_fair = 1

            # 4. 配当比率・総資産上限比率・業種上限比率の考慮 (過度な集中を抑制)
            div_contrib = asset.get("dividend_contribution", 0.0) or 0.0
            is_over_limit = bool(asset.get("is_over_limit", False))
            is_sector_over = bool(asset.get("is_sector_over_limit", False))
            not_overconcentrated = 0 if (div_contrib >= 15.0 or is_over_limit or is_sector_over) else 1

            # 5. シグナルレベル & 総合スコア
            sig_level = 0
            if asset.get("buy_signal") and isinstance(asset["buy_signal"], dict):
                sig_level = asset["buy_signal"].get("level", 0)
            elif asset.get("is_diamond"):
                sig_level = 3
            score = asset.get("score", 0)

            return (yield_tier, has_shield, not_overconcentrated, is_pbr_fair, sig_level, score)

        target_assets.sort(key=get_sort_key, reverse=True)
        top_assets = target_assets[:30]  # 最大30件に制限してトークン溢れを物理防止

        summary_for_llm = dict(summary) if isinstance(summary, dict) else {}
        if total_mv > 0 and not summary_for_llm.get("total_market_value"):
            summary_for_llm["total_market_value"] = total_mv

        anomaly_context = _get_current_month_anomaly_recommendation()

        res = llm_service_instance.diagnose_filtered_recommendations(
            filtered_assets=top_assets,
            preset_name=req.preset_name,
            portfolio_summary=summary_for_llm,
            usd_jpy_rate_detail=usd_jpy_detail,
            force=req.force,
            max_stock_allocation_pct=max_ratio_pct,
            anomaly_context=anomaly_context,
            max_sector_allocation_pct=max_sector_pct
        )

        # 各推薦銘柄に集計済み情報 (dividend_contribution, holding_quantity, concentration_flag, sector_concentration_flag等) を直接マージ (#316, #399, #405)
        if isinstance(res, dict) and "recommendations" in res:
            asset_map = {str(a.get("code")): a for a in all_data}
            for rec in res.get("recommendations", []):
                c_code = str(rec.get("code", ""))
                matched = asset_map.get(c_code, {})
                rec["dividend_contribution"] = matched.get("dividend_contribution", 0.0)
                rec["holding_quantity"] = matched.get("holding_quantity", 0)
                rec["dividend_yield_val"] = matched.get("dividend_yield") or matched.get("yield")
                rec["doe"] = matched.get("doe")
                rec["consecutive_increase_years"] = matched.get("consecutive_increase_years", 0)
                rec["concentration_flag"] = matched.get(
                    "concentration_flag",
                    _build_concentration_flag(0.0, total_mv, max_ratio_pct)
                )
                rec["sector_concentration_flag"] = matched.get(
                    "sector_concentration_flag",
                    _build_sector_concentration_flag(str(rec.get("industry") or "未分類"), 0.0, total_mv, max_sector_pct)
                )
        if isinstance(res, dict) and not res.get("error") and anomaly_context:
            res["anomaly_context"] = anomaly_context

        return res
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error in get_filtered_recommendations: {e}")
        raise HTTPException(status_code=500, detail=f"購入推奨AI診断の実行に失敗しました: {str(e)}")


class IndustryDailySummaryRequest(BaseModel):
    force: bool = False


@app.post("/api/ai-diagnosis/industry-daily-summary")
async def get_industry_daily_summary(req: IndustryDailySummaryRequest):
    """保有銘柄の本日の業種別増減データをもとにGemini AIで市況要因短評を生成 (#317)"""
    try:
        all_assets, metadata = await _get_processed_asset_data(force=False)
        usd_jpy_rate = await asyncio.to_thread(scraper.get_exchange_rate, 'USDJPY=X')
        exchange_rates = {
            "JPY": 1.0,
            "USD": usd_jpy_rate or 155.0
        }

        raw_holdings_list = []
        for asset in all_assets:
            if "error" in asset or not asset.get("holdings"):
                continue
            for holding in asset["holdings"]:
                calculated = portfolio_manager.calculate_holding_values(
                    asset, holding, exchange_rates, TAX_CONFIG
                )
                item = {**asset, **calculated}
                if item.get("asset_type") == "investment_trust":
                    item["industry"] = "投資信託"
                elif "industry" not in item:
                    item["industry"] = "その他"
                raw_holdings_list.append(item)

        daily_industry_data = portfolio_manager.calculate_daily_industry_changes(raw_holdings_list, exchange_rates)

        # 銘柄ごとの当日資産増減額の集約・牽引＆軟調銘柄抽出 (Issue #380)
        stock_change_map = {}
        for item in raw_holdings_list:
            code = item.get("code") or item.get("name") or "unknown"
            qty = float(item.get("quantity") or 0.0)
            if qty <= 0:
                continue
            change_raw = item.get("change")
            change_val = None
            if isinstance(change_raw, (int, float)):
                change_val = float(change_raw)
            elif isinstance(change_raw, str):
                c_str = change_raw.replace(',', '').replace('+', '').replace('円', '').replace('$', '').strip()
                if c_str and c_str not in ['N/A', '---', '']:
                    try:
                        change_val = float(c_str)
                    except ValueError:
                        pass
            if change_val is None:
                continue

            curr = item.get("currency", "JPY")
            rate = exchange_rates.get(curr, 1.0)
            asset_type = item.get("asset_type", "jp_stock")
            if asset_type == "investment_trust":
                chg_per_unit = (change_val / 10000.0) * rate
            else:
                chg_per_unit = change_val * rate
            item_chg_jpy = chg_per_unit * qty

            chg_pct = item.get("change_percent")
            try:
                chg_pct_val = float(str(chg_pct).replace('%', '').replace('+', '').strip()) if chg_pct else 0.0
            except ValueError:
                chg_pct_val = 0.0

            if code not in stock_change_map:
                stock_change_map[code] = {
                    "code": item.get("code", ""),
                    "name": item.get("name", code),
                    "industry": item.get("industry", "その他"),
                    "daily_change_jpy": 0.0,
                    "change_percent": chg_pct_val
                }
            stock_change_map[code]["daily_change_jpy"] += item_chg_jpy

        stocks_list = list(stock_change_map.values())
        top_losing_assets = sorted(
            [s for s in stocks_list if s["daily_change_jpy"] < 0],
            key=lambda x: x["daily_change_jpy"]
        )[:5]
        top_gaining_assets = sorted(
            [s for s in stocks_list if s["daily_change_jpy"] > 0],
            key=lambda x: x["daily_change_jpy"],
            reverse=True
        )[:5]

        # 最新の市況ニュースヘッドライン取得 (Issue #380)
        news_headlines = []
        try:
            news_headlines = await asyncio.to_thread(
                scraper.fetch_market_news_headlines,
                limit=5,
                force=req.force
            )
        except Exception as e:
            logger.warning(f"Failed to fetch market news headlines for industry summary: {e}")
            news_headlines = []

        # 市場サマリーの取得 (metadata.market_indices から抽出)
        market_summary = None
        if metadata and "market_indices" in metadata:
            indices_map = {}
            for idx in metadata["market_indices"]:
                code = idx.get("code")
                if code:
                    indices_map[code] = idx
                    if "998407" in code or "日経平均" in idx.get("name", ""):
                        indices_map["N225"] = idx
                    elif "TOPIX" in idx.get("name", ""):
                        indices_map["TOPIX"] = idx
            market_summary = {"indices": indices_map}

        res = llm_service_instance.diagnose_industry_daily_changes(
            daily_industry_data=daily_industry_data,
            market_summary=market_summary,
            top_losing_assets=top_losing_assets,
            top_gaining_assets=top_gaining_assets,
            news_headlines=news_headlines,
            force=req.force
        )
        return res
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error in get_industry_daily_summary: {e}")
        raise HTTPException(status_code=500, detail=f"業種別AI市況短評の生成に失敗しました: {str(e)}")


class MarketVolatilitySummaryRequest(BaseModel):
    force: bool = False


@app.post("/api/market-volatility/summary", tags=["AI Diagnosis"])
async def get_market_volatility_summary(req: MarketVolatilitySummaryRequest):
    """
    日経平均・TOPIX・為替（ドル円）等の変動要因をニュースRSSおよび業種別騰落から収集・AI要約して返す（Issue #349）。
    """
    try:
        res_data = await _get_processed_asset_data(force=False)
        if isinstance(res_data, tuple):
            all_assets, metadata = res_data
        else:
            all_assets, metadata = res_data, {}

        raw_indices = (metadata or {}).get("market_indices", [])
        market_indices = []
        vol_config = get_config("market_volatility_monitoring", {}) or {}
        for idx in raw_indices:
            item_copy = dict(idx)
            if "is_volatile" not in item_copy:
                evaluate_market_volatility(item_copy, vol_config)
            market_indices.append(item_copy)

        # 国内株の業種別平均変動率を算出（保有有無を問わず監視銘柄全体からセクター動向を把握）
        sector_changes: Dict[str, List[float]] = {}
        for asset in (all_assets or []):
            if not isinstance(asset, dict) or "error" in asset:
                continue
            if asset.get("asset_type", "jp_stock") != "jp_stock":
                continue
            ind = asset.get("industry") or "その他"
            raw_pct = asset.get("change_percent")
            if raw_pct is None or raw_pct == "N/A" or raw_pct == "---":
                continue
            try:
                pct_val = float(str(raw_pct).replace("%", "").replace("+", "").replace(",", "").strip())
                sector_changes.setdefault(ind, []).append(pct_val)
            except (ValueError, TypeError):
                continue

        sector_averages = []
        for ind, vals in sector_changes.items():
            if vals:
                avg_pct = round(sum(vals) / len(vals), 2)
                sector_averages.append({
                    "industry": ind,
                    "avg_change_percent": avg_pct,
                    "count": len(vals)
                })

        sorted_desc = sorted(sector_averages, key=lambda x: x["avg_change_percent"], reverse=True)
        sorted_asc = sorted(sector_averages, key=lambda x: x["avg_change_percent"])
        top_gainers = [s for s in sorted_desc if s["avg_change_percent"] > 0][:5]
        top_losers = [s for s in sorted_asc if s["avg_change_percent"] < 0][:5]
        sector_summary = {
            "top_gainers": top_gainers,
            "top_losers": top_losers
        }

        # 最新市況・為替ニュースRSSの取得
        news_headlines = await asyncio.to_thread(
            scraper.fetch_market_news_headlines, 12, req.force
        )

        # 季節性・投資アノマリーコンテキストの構築 (#363)
        anomaly_context = _build_current_anomaly_context()

        # Gemini AI による要因構造化要約（NO_API_KEYや通信エラー時も安全に辞書返却）
        try:
            ai_analysis = await asyncio.to_thread(
                llm_service_instance.diagnose_market_volatility_factors,
                market_indices,
                news_headlines,
                sector_summary,
                anomaly_context,
                req.force
            )
        except Exception as llm_err:
            logger.warning(f"LLM diagnosis fallback in get_market_volatility_summary: {llm_err}")
            ai_analysis = {
                "error": "AI_ERROR",
                "message": f"AI要約の生成中にエラーが発生しました（ニュース一覧と指標データは参照可能です）: {str(llm_err)}"
            }

        has_volatile_index = any(bool(idx.get("is_volatile")) for idx in market_indices)

        return {
            "market_indices": market_indices,
            "has_volatile_index": has_volatile_index,
            "sector_summary": sector_summary,
            "news_headlines": news_headlines,
            "anomaly_context": anomaly_context,
            "ai_analysis": ai_analysis
        }
    except HTTPException as he:
        raise he
    except Exception as e:
        logger.error(f"Error in get_market_volatility_summary: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"市況・為替変動要因の取得に失敗しました: {str(e)}")



