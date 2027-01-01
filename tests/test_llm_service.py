import os
import json
import time
import re
import pytest
from unittest.mock import MagicMock, patch
from llm_service import LLMDiagnosisService
from investment_policy_manager import InvestmentPolicyManager

@pytest.fixture
def policy_manager(tmp_path):
    test_file = os.path.join(tmp_path, "test_investment_policy.json")
    pm = InvestmentPolicyManager(filepath=test_file)
    pm.save_config(api_key="mock_api_key_123")
    return pm

def test_missing_api_key(tmp_path):
    test_file = os.path.join(tmp_path, "no_key_policy.json")
    pm = InvestmentPolicyManager(filepath=test_file)
    service = LLMDiagnosisService(policy_manager=pm)
    
    with patch.dict(os.environ, {}, clear=True):
        res = service.diagnose_stock({"code": "7164", "name": "全国保証"})
        assert res.get("error") is True
        assert res.get("error_code") == "NO_API_KEY"

@patch("requests.post")
def test_successful_diagnosis(mock_post, policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": '''{
                                "fit_level": "fit",
                                "confidence_score": 92,
                                "decision_label": "【強い買い（コア）】",
                                "estimated_yield": "約4.4%",
                                "recommended_shares": "約3株〜4株",
                                "shield_and_valuation": "DOE4.0%下限を掲げており、PBR0.95倍と良好。",
                                "business_10y_eval": "住宅ローン保証のニッチトップ。",
                                "tactical_advice": "S株ナンピン買い下がり推奨。",
                                "summary": "高配当・低PBRかつ還元の盾を備えたコア銘柄。"
                            }'''
                        }
                    ]
                }
            }
        ]
    }
    mock_post.return_value = mock_response

    stock_data = {
        "code": "7164",
        "name": "全国保証",
        "price": 4500
    }
    res = service.diagnose_stock(stock_data)

    assert res.get("error") is None or res.get("error") is False
    assert res["fit_level"] == "fit"
    assert res["confidence_score"] == 92
    assert res["decision_label"] == "【強い買い（コア）】"
    assert res["is_cached"] is False

@patch("requests.post")
def test_cache_hit_and_miss(mock_post, policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": '{"fit_level": "fit", "summary": "初回"}'}]}}]
    }
    mock_post.return_value = mock_response

    stock_data = {"code": "7164", "name": "全国保証"}

    # 1回目 (Miss)
    res1 = service.diagnose_stock(stock_data)
    assert res1["is_cached"] is False
    assert mock_post.call_count == 1

    # 2回目 (Hit)
    res2 = service.diagnose_stock(stock_data)
    assert res2["is_cached"] is True
    assert mock_post.call_count == 1  # 通信は発生しない

@patch("requests.post")
def test_force_bypass_cache(mock_post, policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": '{"fit_level": "fit", "summary": "診断結果"}'}]}}]
    }
    mock_post.return_value = mock_response

    stock_data = {"code": "7164", "name": "全国保証"}

    # 初回
    service.diagnose_stock(stock_data)
    assert mock_post.call_count == 1

    # force=True で強制再診断
    res = service.diagnose_stock(stock_data, force=True)
    assert res["is_cached"] is False
    assert mock_post.call_count == 2

@patch("requests.post")
def test_prompt_change_invalidates_cache(mock_post, policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": '{"fit_level": "fit"}'}]}}]
    }
    mock_post.return_value = mock_response

    stock_data = {"code": "7164"}

    # 初回
    service.diagnose_stock(stock_data)
    assert mock_post.call_count == 1

    # 投資方針プロンプトを変更
    policy_manager.save_config(policy_prompt="新しい変更後のプロンプト")
    
    # 2回目 (ハッシュ変更のためキャッシュHitせず再実行)
    res = service.diagnose_stock(stock_data)
    assert res["is_cached"] is False
    assert mock_post.call_count == 2

@patch("requests.post")
def test_error_response_not_cached(mock_post, policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    
    mock_response = MagicMock()
    mock_response.status_code = 400
    mock_response.json.return_value = {"error": {"message": "API key not valid"}}
    mock_post.return_value = mock_response

    stock_data = {"code": "7164"}

    # 1回目 (エラー発生)
    res1 = service.diagnose_stock(stock_data)
    assert res1.get("error") is True

    # 2回目 (エラーなのでキャッシュされず再実行される)
    res2 = service.diagnose_stock(stock_data)
    assert res2.get("error") is True
    assert mock_post.call_count == 2

@patch("requests.post")
def test_lru_eviction(mock_post, policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    service.MAX_CACHE_SIZE = 2  # テスト用に上限を2に設定

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": '{"fit_level": "fit"}'}]}}]
    }
    mock_post.return_value = mock_response

    # 1001, 1002 をキャッシュ
    service.diagnose_stock({"code": "1001"})
    time.sleep(0.01)
    service.diagnose_stock({"code": "1002"})
    assert len(service._cache) == 2

    # 1003 を追加 ➔ 最も古い 1001 が溢れて破棄される
    time.sleep(0.01)
    service.diagnose_stock({"code": "1003"})
    assert len(service._cache) == 2
    assert "1001_jp_stock" not in service._cache
    assert "1002_jp_stock" in service._cache
    assert "1003_jp_stock" in service._cache

@patch("requests.post")
def test_clear_cache(mock_post, policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": '{"fit_level": "fit"}'}]}}]
    }
    mock_post.return_value = mock_response

    service.diagnose_stock({"code": "7164"})
    assert len(service._cache) == 1

    service.clear_cache()
    assert len(service._cache) == 0

def test_yield_key_prompt_building(policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    # パターン1: 'yield' キーが存在するケース
    stock_data1 = {
        "code": "6200",
        "name": "インソース",
        "price": 713,
        "yield": 4.91,
        "per": 13.61,
        "pbr": 4.44,
        "roe": 36.84,
        "payout_ratio": 69.6
    }
    prompt1 = service._build_prompt(stock_data1, None, "テスト方針")
    assert "銘柄コード: 6200" in prompt1
    assert "予想配当利回り: 4.91 %" in prompt1
    assert "ROE(自己資本利益率): 36.84 %" in prompt1

    # パターン2: 'yield' が存在せず 'dividend_yield' キーをフォールバック参照するケース ('%'文字含む文字列)
    stock_data2 = {
        "code": "7164",
        "name": "全国保証",
        "dividend_yield": "3.80%",
        "roe": "12.5"
    }
    prompt2 = service._build_prompt(stock_data2, None, "テスト方針")
    assert "銘柄コード: 7164" in prompt2
    assert "予想配当利回り: 3.80 %" in prompt2

    # パターン3: 利回りデータが欠損しているケース (N/A)
    stock_data3 = {
        "code": "9999",
        "name": "サンプル",
        "yield": None,
        "dividend_yield": "N/A"
    }
    prompt3 = service._build_prompt(stock_data3, None, "テスト方針")
    assert "予想配当利回り: N/A %" in prompt3

def test_performance_summary_and_eps_building(policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    stock_data = {
        "code": "6200",
        "name": "インソース",
        "price": 713,
        "eps": 52.4,
        "market_cap": "60778000000",
        "per": 13.61,
        "pbr": 4.44,
        "roe": 36.84
    }
    prompt = service._build_prompt(stock_data, None, "テスト方針")
    assert "EPS(1株利益): 52.4 円" in prompt
    assert "時価総額: 607 億円" in prompt

    # パースの検証 (performance_summaryの抽出)
    raw_text = '{"fit_level": "fit", "performance_summary": "直近のEPSは52.4円で順調に推移しています。"}'
    parsed = service._parse_llm_json(raw_text)
    assert parsed["performance_summary"] == "直近のEPSは52.4円で順調に推移しています。"


def test_market_cap_formatting_detailed(policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    
    # 1. 兆円単位
    p1 = service._build_prompt({"code": "7203", "market_cap": 2500000000000}, None, "方針")
    assert "時価総額: 2.50 兆円" in p1

    # 2. 億円単位
    p2 = service._build_prompt({"code": "6200", "market_cap": 60778000000}, None, "方針")
    assert "時価総額: 607 億円" in p2

    # 3. 円単位 (1億円未満)
    p3 = service._build_prompt({"code": "9999", "market_cap": 85000000}, None, "方針")
    assert "時価総額: 85,000,000 円" in p3

    # 4. カンマ付き文字列
    p4 = service._build_prompt({"code": "7203", "market_cap": "1,200,000,000,000"}, None, "方針")
    assert "時価総額: 1.20 兆円" in p4

    # 5. 欠損・特殊表記 (N/A, --, None, "")
    for missing_val in ["N/A", "--", None, ""]:
        p = service._build_prompt({"code": "0000", "market_cap": missing_val}, None, "方針")
        assert "時価総額: N/A" in p

    # 6. 数値に変換できない不正文字列
    p_invalid = service._build_prompt({"code": "0000", "market_cap": "非数値データ"}, None, "方針")
    assert "時価総額: 非数値データ" in p_invalid


def test_eps_prompt_building_variations(policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)

    # float
    p1 = service._build_prompt({"code": "1111", "eps": 123.45}, None, "方針")
    assert "EPS(1株利益): 123.45 円" in p1

    # int
    p2 = service._build_prompt({"code": "2222", "eps": 200}, None, "方針")
    assert "EPS(1株利益): 200 円" in p2

    # 文字列
    p3 = service._build_prompt({"code": "3333", "eps": "350.0"}, None, "方針")
    assert "EPS(1株利益): 350.0 円" in p3

    # 欠損
    p4 = service._build_prompt({"code": "4444"}, None, "方針")
    assert "EPS(1株利益): N/A 円" in p4


def test_performance_summary_fallback_on_missing_key(policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    
    # 応答JSONに performance_summary が含まれない場合
    raw_text = '{"fit_level": "fit", "decision_label": "【判定】", "summary": "概要"}'
    parsed = service._parse_llm_json(raw_text)
    assert parsed["performance_summary"] == "直近業績（EPS・収益性）データに基づき持続可能な配当維持力を検証済みです。"


def test_material_exhaustion_eval_prompt_and_parsing(policy_manager):
    service = LLMDiagnosisService(policy_manager=policy_manager)
    stock_data = {
        "code": "6200",
        "name": "インソース",
        "price": 713,
        "exhaustion_signal": {
            "type": "sell_the_fact",
            "label": "🚨 出尽くし警戒",
            "recommended_action": "買われすぎ高値圏からの反落初動。"
        }
    }
    prompt = service._build_prompt(stock_data, None, "テスト方針")
    assert "テクニカル材料出尽くし検知: 🚨 出尽くし警戒 - 買われすぎ高値圏からの反落初動。" in prompt
    assert "【材料出尽くし感（好材料出尽くし下落リスク / 悪材料アク抜け大底判定）やマクロ地政学・災害・米国市況ショックの影響度】" in prompt

    # JSONパースの検証
    raw_text = '{"fit_level": "caution", "material_exhaustion_eval": "好材料出尽くしによる一時的な利益確定売りが発生しています。"}'
    parsed = service._parse_llm_json(raw_text)
    assert parsed["material_exhaustion_eval"] == "好材料出尽くしによる一時的な利益確定売りが発生しています。"

    # キー欠損フォールバックの検証
    raw_missing = '{"fit_level": "fit"}'
    parsed_missing = service._parse_llm_json(raw_missing)
    assert parsed_missing["material_exhaustion_eval"] == "テクニカル指標およびマクロ要因に基づく材料出尽くしリスクを分析済みです。"


def test_trend_analysis_prompt_and_parsing(policy_manager):
    """Issue #268: 移動平均線(75日/200日)・乖離率・トレンド状態のプロンプト構築とtrend_analysisパースの検証"""
    service = LLMDiagnosisService(policy_manager=policy_manager)
    stock_data = {
        "code": "7203",
        "name": "トヨタ自動車",
        "price": 2950,
        "moving_average_75": 3000,
        "moving_average_200": 2920,
    }
    prompt = service._build_prompt(stock_data, None, "テスト方針")
    assert "75日移動平均線 (MA75): 3,000.0 円 (乖離率: -1.7%)" in prompt
    assert "200日移動平均線 (MA200): 2,920.0 円 (乖離率: +1.0%)" in prompt
    assert "移動平均トレンド状態: ⛅ 中期調整 (75日線下・200日線上: 絶好の押し目圏)" in prompt
    assert "trend_analysis" in prompt

    # JSONパースの検証
    raw_text = '{"fit_level": "fit", "trend_analysis": "75日線下の中期調整圏ですが200日線の上を維持しており押し目買いチャンスです。"}'
    parsed = service._parse_llm_json(raw_text)
    assert parsed["trend_analysis"] == "75日線下の中期調整圏ですが200日線の上を維持しており押し目買いチャンスです。"


@patch("requests.post")
def test_diagnose_profit_taking_success_and_cache(mock_post, policy_manager):
    """diagnose_profit_taking の正常動作、パース、キャッシュ独立性のテスト (#281)"""
    service = LLMDiagnosisService(policy_manager=policy_manager)

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [{
            "content": {
                "parts": [{
                    "text": '{"action": "PARTIAL_SELL", "action_label": "🟡 一部利確・元本回収を推奨", "target_sell_ratio": "保有株数の1/2", "fundamentals_analysis": "業績好調ですが利回り低下", "profit_taking_advice": "元本回収して他高配当株へ乗り換えを推奨", "summary": "一部利確推奨"}'
                }]
            }
        }]
    }
    mock_post.return_value = mock_response

    item = {
        "code": "4751",
        "name": "サイバーエージェント",
        "quantity": 200,
        "market_value": 600000.0,
        "profit_loss": 300000.0,
        "estimated_annual_dividend": 10000.0,
        "dividend_years_ratio": 30.0,
        "dividend_yield": 1.67,
        "profit_taking_badge": {"level": 4, "label": "💎 配当30年分達成"}
    }

    # 1回目 (リアルタイム呼び出し)
    res1 = service.diagnose_profit_taking(item)
    assert res1["error"] is False
    assert res1["action"] == "PARTIAL_SELL"
    assert res1["action_label"] == "🟡 一部利確・元本回収を推奨"
    assert res1["is_cached"] is False
    assert mock_post.call_count == 1

    # 2回目 (キャッシュHit)
    res2 = service.diagnose_profit_taking(item)
    assert res2["error"] is False
    assert res2["is_cached"] is True
    assert mock_post.call_count == 1  # requests.post は再実行されない

    # 適合度診断のキャッシュと干渉していないこと
    assert len(service._cache) == 0
    assert len(service._profit_taking_cache) == 1


def test_build_profit_taking_prompt_override_rule(policy_manager):
    """プロンプト内に超高騰オーバーライド規則が含まれているかテスト (#281)"""
    service = LLMDiagnosisService(policy_manager=policy_manager)
    item = {
        "code": "7203",
        "name": "トヨタ自動車",
        "market_value": 600000,
        "profit_loss": 200000,
        "estimated_annual_dividend": 20000,
        "dividend_years_ratio": 10.0,
        "dividend_yield": 3.33
    }
    prompt = service._build_profit_taking_prompt(item, "長期保有・配当金重視")
    assert "【重要判定規則：業種将来性・日本政府国策投資・株主還元姿勢と利確の適正バランシングルール】" in prompt
    assert "トヨタ自動車 (コード: 7203)" in prompt
    assert "PARTIAL_SELL" in prompt


def test_diagnose_profit_taking_missing_api_key(tmp_path):
    """利確AI診断におけるAPIキー欠損テスト (#281)"""
    import requests
    test_file = os.path.join(tmp_path, "no_key_policy.json")
    pm = InvestmentPolicyManager(filepath=test_file)
    service = LLMDiagnosisService(policy_manager=pm)

    with patch.dict(os.environ, {}, clear=True):
        res = service.diagnose_profit_taking({"code": "7203", "name": "トヨタ自動車"})
        assert res.get("error") is True
        assert res.get("error_code") == "NO_API_KEY"


@patch("requests.post")
def test_diagnose_profit_taking_invalid_key_and_errors(mock_post, policy_manager):
    """利確AI診断における無効APIキー、タイムアウト、壊れたJSONフォールバックテスト (#281)"""
    import requests
    service = LLMDiagnosisService(policy_manager=policy_manager)

    # 1. 無効キー (400 API_KEY_INVALID)
    mock_resp_400 = MagicMock()
    mock_resp_400.status_code = 400
    mock_resp_400.text = "API_KEY_INVALID: Key not valid"
    mock_post.return_value = mock_resp_400

    res_inv = service.diagnose_profit_taking({"code": "7203"})
    assert res_inv.get("error") is True
    assert res_inv.get("error_code") == "INVALID_API_KEY"

    # 2. タイムアウト
    mock_post.side_effect = requests.exceptions.Timeout("Timeout")
    res_timeout = service.diagnose_profit_taking({"code": "7203"})
    assert res_timeout.get("error") is True
    assert res_timeout.get("error_code") in ("TIMEOUT", "TIMEOUT_ERROR")

    # 3. 壊れたJSONの安全フォールバック
    mock_post.side_effect = None
    mock_resp_invalid_json = MagicMock()
    mock_resp_invalid_json.status_code = 200
    mock_resp_invalid_json.json.return_value = {
        "candidates": [{
            "content": {
                "parts": [{
                    "text": "これは壊れたJSONテキストです。{action: invalid..."
                }]
            }
        }]
    }
    mock_post.return_value = mock_resp_invalid_json

    res_bad_json = service.diagnose_profit_taking({"code": "7203"}, force=True)
    assert res_bad_json.get("error") is False
    assert res_bad_json.get("action") == "PARTIAL_SELL"
    assert "🟡 一部利確・元本回収を推奨" in res_bad_json.get("action_label")
    assert "industry_growth_evaluation" in res_bad_json


def test_build_profit_taking_prompt_industry_and_policy(policy_manager):
    """利確AI診断プロンプトにおける業種、国策投資キーワード、および拡充ファンダメンタルズの検証 (#283)"""
    service = LLMDiagnosisService(policy_manager=policy_manager)
    holding_item = {
        "code": "7203",
        "name": "トヨタ自動車",
        "industry": "輸送用機器",
        "asset_type": "jp_stock",
        "quantity": 100,
        "market_value": 300000.0,
        "profit_loss": 100000.0,
        "estimated_annual_dividend": 9000.0,
        "dividend_years_ratio": 11.1,
        "dividend_yield": "3.00",
        "per": "10.2",
        "pbr": "1.1",
        "roe": "12.5",
        "eps": "250.0",
        "market_cap": "40兆円",
        "payout_ratio": "30.0"
    }

    prompt = service._build_profit_taking_prompt(holding_item, "国策成長投資を重視する方針")
    assert "所属業種/セクター: 輸送用機器" in prompt
    assert "時価総額: 40兆円" in prompt
    assert "EPS: 250.0" in prompt
    assert "日本政府が長期的な政策投資・予算投入を行っている国策テーマ" in prompt
    assert "安易に「FULL_SELL（全額利確）」を判定してはなりません" in prompt
    assert "industry_growth_evaluation" in prompt


def test_build_profit_taking_prompt_doe_and_dividend_policy_issue285(policy_manager):
    """Issue #285: 利確AI診断プロンプトにおけるDOE、連続増配年数、および累進配当優遇ルールの検証"""
    service = LLMDiagnosisService(policy_manager=policy_manager)
    holding_item = {
        "code": "8309",
        "name": "三井住友トラスト",
        "industry": "銀行業",
        "asset_type": "jp_stock",
        "quantity": 100,
        "market_value": 400000.0,
        "profit_loss": 150000.0,
        "estimated_annual_dividend": 16000.0,
        "dividend_years_ratio": 9.375,
        "dividend_yield": "4.00",
        "per": "11.0",
        "pbr": "0.7",
        "roe": "8.5",
        "eps": "300.0",
        "market_cap": "3兆円",
        "payout_ratio": "40.0",
        "doe": 4.5,
        "consecutive_increase_years": 5
    }

    prompt = service._build_profit_taking_prompt(holding_item, "累進配当方針・DOE採用企業重視")
    assert "DOE: 4.5%" in prompt
    assert "還元姿勢: 5年連続増配" in prompt
    assert "累進配当方針・DOE導入・株主還元姿勢の重視（減配リスク抑制）" in prompt
    assert "減配リスクが極めて低く配当の安定性・成長性が担保されている銘柄" in prompt


def test_fetch_market_fibonacci_llm_no_api_key_issue293():
    """案件 #293: API Key 未設定時に NameError が出ず安全に NO_API_KEY を返却するか検証"""
    from unittest.mock import MagicMock
    mock_policy_manager = MagicMock()
    mock_policy_manager.get_effective_api_key.return_value = ""

    service = LLMDiagnosisService(policy_manager=mock_policy_manager)
    res = service.fetch_market_fibonacci_llm(current_n225=38000, current_topix=2600)
    assert res.get("error") is True
    assert res.get("message") == "NO_API_KEY"


def test_fetch_market_fibonacci_llm_direct_issue293(policy_manager):
    """案件 #293: fetch_market_fibonacci_llm が NameError (get_effective_api_key, get_config) なく正常動作するか直接テスト"""
    from unittest.mock import patch, MagicMock

    policy_manager.save_config(api_key="test_api_key_dummy_293")
    service = LLMDiagnosisService(policy_manager=policy_manager)

    mock_gemini_json = """{
        "n225": {"high_price": 72353.0, "high_date": "2026-06", "low_price": 30500.29, "low_date": "2023-10"},
        "topix": {"high_price": 4101.96, "high_date": "2026-07", "low_price": 2217.10, "low_date": "2023-10"},
        "market_commentary": "テスト相場解説"
    }"""

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": mock_gemini_json}]
                }
            }
        ]
    }

    with patch("requests.post", return_value=mock_response):
        # 1. 現在値が高値を下回る通常のケース (繰り上がりなし)
        result = service.fetch_market_fibonacci_llm(current_n225=68308, current_topix=4000)
        assert "n225" in result
        assert result["n225"]["high_price"] == 72353.0
        assert result["topix"]["high_price"] == 4101.96
        assert result["market_commentary"] == "テスト相場解説"

        # 2. 現在値が最高値を下から突破するケース (#295: TOPIX 4176 > 4101.96)
        result_new_high = service.fetch_market_fibonacci_llm(current_n225=40000, current_topix=4176)
        assert result_new_high["topix"]["high_price"] == 4176.0


def test_fetch_market_fibonacci_llm_individual_commentaries_issue389(policy_manager):
    """Issue #389: fetch_market_fibonacci_llm が日経平均とTOPIXの個別解説を正常にパースするか検証"""
    from unittest.mock import patch, MagicMock

    policy_manager.save_config(api_key="test_api_key_dummy_389")
    service = LLMDiagnosisService(policy_manager=policy_manager)

    mock_gemini_json = """{
        "n225": {
            "high_price": 72353.0, "high_date": "2026-06", "low_price": 30500.29, "low_date": "2023-10",
            "commentary": "日経平均は半導体株の調整一巡から反発基調です。"
        },
        "topix": {
            "high_price": 4101.96, "high_date": "2026-07", "low_price": 2217.10, "low_date": "2023-10",
            "commentary": "TOPIXは銀行株などバリュー株の買い支えが続いています。"
        }
    }"""

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": mock_gemini_json}]
                }
            }
        ]
    }

    with patch("requests.post", return_value=mock_response):
        result = service.fetch_market_fibonacci_llm(current_n225=39000, current_topix=2700)
        assert result["error"] is False
        assert result["n225"]["commentary"] == "日経平均は半導体株の調整一巡から反発基調です。"
        assert result["topix"]["commentary"] == "TOPIXは銀行株などバリュー株の買い支えが続いています。"
        # 後方互換性フォールバックで market_commentary も自動生成されていること
        assert "日経平均は半導体株" in result["market_commentary"]
        assert "TOPIXは銀行株" in result["market_commentary"]


def test_fetch_market_fibonacci_llm_rebound_scenarios_issue393(policy_manager):
    """Issue #393: fetch_market_fibonacci_llm が反転/続落シナリオを正しくパースし、プロンプトにバイアス前提を含めるか検証"""
    from unittest.mock import patch, MagicMock

    policy_manager.save_config(api_key="test_api_key_dummy_393")
    service = LLMDiagnosisService(policy_manager=policy_manager)

    mock_gemini_json = """{
        "n225": {
            "high_price": 72353.0, "high_date": "2026-06", "low_price": 30500.29, "low_date": "2023-10",
            "commentary": "日経平均の全体解説です。",
            "rebound_scenario": "38.2%戻しラインおよび25日線が下支えとなり、直近高値を目指す展開が期待されます。",
            "continuation_scenario": "下値支持線を割り込んだ場合、次の50%戻しラインまでの調整が警戒されます。"
        },
        "topix": {
            "high_price": 4101.96, "high_date": "2026-07", "low_price": 2217.10, "low_date": "2023-10",
            "commentary": "TOPIXの全体解説です。",
            "rebound_scenario": "PBR1倍水準およびフィボナッチ節目での押し目買いが優勢です。",
            "continuation_scenario": "200日線を下回ると戻り売り圧力が強まるリスクがあります。"
        }
    }"""

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": mock_gemini_json}]
                }
            }
        ]
    }

    n225_bias = {
        "rebound_probability": 65,
        "fall_probability": 35,
        "upper_target": {"name": "23.6%戻し", "price": 42000.0, "diff_pct": 5.2},
        "lower_target": {"name": "50.0%戻し", "price": 37000.0, "diff_pct": -4.1},
        "factors": [{"factor": "RSI売られすぎ", "impact": "+15%"}]
    }
    topix_bias = {
        "rebound_probability": 60,
        "fall_probability": 40,
        "upper_target": {"name": "23.6%戻し", "price": 2850.0, "diff_pct": 4.5},
        "lower_target": {"name": "38.2%戻し", "price": 2600.0, "diff_pct": -3.8},
        "factors": [{"factor": "75日線支持", "impact": "+10%"}]
    }

    with patch("requests.post", return_value=mock_response) as mock_post:
        result = service.fetch_market_fibonacci_llm(
            current_n225=39000,
            current_topix=2700,
            n225_bias=n225_bias,
            topix_bias=topix_bias
        )
        assert result["error"] is False
        assert result["n225"]["rebound_scenario"] == "38.2%戻しラインおよび25日線が下支えとなり、直近高値を目指す展開が期待されます。"
        assert result["n225"]["continuation_scenario"] == "下値支持線を割り込んだ場合、次の50%戻しラインまでの調整が警戒されます。"
        assert result["topix"]["rebound_scenario"] == "PBR1倍水準およびフィボナッチ節目での押し目買いが優勢です。"
        assert result["topix"]["continuation_scenario"] == "200日線を下回ると戻り売り圧力が強まるリスクがあります。"

        # プロンプト内にテクニカル推計前提が埋め込まれていることを検証
        call_kwargs = mock_post.call_args[1]
        sent_body = call_kwargs.get("json", {})
        prompt_text = sent_body["contents"][0]["parts"][0]["text"]
        assert "テクニカル推計前提" in prompt_text
        assert "テクニカル反発強度 65%" in prompt_text
        assert "上値目処: 23.6%戻し" in prompt_text



def test_diagnose_anomaly_no_api_key_issue298(tmp_path):
    """案件 #298: APIキー未設定時に diagnose_anomaly が NO_API_KEY を返却するか検証"""
    test_file = os.path.join(tmp_path, "no_key_policy_298.json")
    pm = InvestmentPolicyManager(filepath=test_file)
    service = LLMDiagnosisService(policy_manager=pm)
    
    with patch.dict(os.environ, {}, clear=True):
        res = service.diagnose_anomaly(month=5, anomaly_info={"title": "5月に売れ"})
        assert res.get("error") is True
        assert res.get("error_code") == "NO_API_KEY"


def test_diagnose_anomaly_success_and_cache_issue298(policy_manager):
    """案件 #298: diagnose_anomaly の正常レスポンスとキャッシュ動作の検証"""
    service = LLMDiagnosisService(policy_manager=policy_manager)

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": "5月のアノマリー解説テキスト。"}]
                }
            }
        ]
    }

    anomaly_info = {
        "title": "Sell in May",
        "summary": "5月に売れ",
        "risk_level": "high",
        "reasons": ["決算通過"],
        "actions": "ポジション調整"
    }

    with patch("requests.post", return_value=mock_response) as mock_post:
        # 初回実行（キャッシュなし）
        res1 = service.diagnose_anomaly(month=5, anomaly_info=anomaly_info)
        assert res1.get("error") is False
        assert res1.get("commentary") == "5月のアノマリー解説テキスト。"
        assert res1.get("is_cached") is False
        assert mock_post.call_count == 1

        # 2回目実行（キャッシュヒット）
        res2 = service.diagnose_anomaly(month=5, anomaly_info=anomaly_info)
        assert res2.get("error") is False
        assert res2.get("is_cached") is True
        assert mock_post.call_count == 1

        # force=True実行（キャッシュバイパス）
        res3 = service.diagnose_anomaly(month=5, anomaly_info=anomaly_info, force=True)
        assert res3.get("error") is False
        assert res3.get("is_cached") is False
        assert mock_post.call_count == 2


def test_diagnose_anomaly_social_context_json_issue395(policy_manager):
    """Issue #395: diagnose_anomaly の社会的情勢コンテキスト連携・JSONパース・クリッピング・フォールバック検証"""
    policy_manager.save_config(api_key="test_api_key_dummy_395")
    service = LLMDiagnosisService(policy_manager=policy_manager)

    anomaly_info = {
        "title": "Sell in May",
        "summary": "5月に売れ",
        "risk_level": "high",
        "reasons": ["決算通過"],
        "actions": "ポジション調整",
        "buy_recommendation": {"score": 35, "stance_label": "🔴 購入控えめ"}
    }
    market_context = {"price": 38500.0, "change_pct": -1.5, "ma75_diff_pct": -2.1}
    news_headlines = [{"title": "米金利上昇警戒で東京市場は軟調", "source": "日経"}]

    # 1. 正常JSONパース & ai_adjustment の範囲クリッピング (-40 -> -25)
    mock_json_text = """```json
    {
        "social_risk_summary": "米金利上昇と地政学リスクで軟調地合い。",
        "ai_adjustment": -40,
        "adjusted_stance": "購入控えめ・厳選のみ",
        "target_stock_criteria": "将来性があり直近業績好調な割安株のみを厳選。",
        "commentary": "5月の季節的警戒に加え米金利上昇が重荷のため守りを固めましょう。"
    }
    ```"""
    mock_res_1 = MagicMock()
    mock_res_1.status_code = 200
    mock_res_1.json.return_value = {"candidates": [{"content": {"parts": [{"text": mock_json_text}]}}]}

    with patch("requests.post", return_value=mock_res_1) as mock_post:
        res = service.diagnose_anomaly(
            month=5,
            anomaly_info=anomaly_info,
            force=True,
            market_context=market_context,
            news_headlines=news_headlines
        )
        assert res["error"] is False
        assert res["ai_adjustment"] == -25  # -25〜+15にクリッピングされること
        assert res["social_risk_summary"] == "米金利上昇と地政学リスクで軟調地合い。"
        assert res["adjusted_stance"] == "購入控えめ・厳選のみ"
        assert "割安株のみ" in res["target_stock_criteria"]
        assert "守りを固めましょう" in res["commentary"]

        # maxOutputTokens が 1024 以上であり、プロンプトにニュースが含まれること
        sent_body = mock_post.call_args.kwargs.get("json", {})
        assert sent_body["generationConfig"]["maxOutputTokens"] >= 1024
        prompt_text = sent_body["contents"][0]["parts"][0]["text"]
        assert "米金利上昇警戒で東京市場は軟調" in prompt_text
        assert "38,500円" in prompt_text

    # 2. JSON途中切れ・非JSON応答時の安全フォールバック
    mock_res_2 = MagicMock()
    mock_res_2.status_code = 200
    mock_res_2.json.return_value = {"candidates": [{"content": {"parts": [{"text": "通常のテキスト解説のみ。"}]}}]}

    with patch("requests.post", return_value=mock_res_2):
        res_fb = service.diagnose_anomaly(month=5, anomaly_info=anomaly_info, force=True)
        assert res_fb["error"] is False
        assert res_fb["commentary"] == "通常のテキスト解説のみ。"
        assert res_fb["ai_adjustment"] == 0
        assert res_fb["social_risk_summary"] == ""
        assert res_fb["target_stock_criteria"] == ""
        assert res_fb["target_metrics"] == []


def test_diagnose_anomaly_target_metrics_sanitize_issue397(policy_manager):
    """Issue #397: diagnose_anomaly の target_metrics パース・件数/文字数制限・不正型除外検証"""
    policy_manager.save_config(api_key="test_api_key_dummy_397")
    service = LLMDiagnosisService(policy_manager=policy_manager)
    anomaly_info = {"title": "12月", "summary": "年末高", "risk_level": "low", "reasons": [], "actions": ""}

    # 1. 不正型混入・24文字超長文・5件以上の配列が正しくサニタイズされること
    mock_json = """{
        "social_risk_summary": "安定推移",
        "ai_adjustment": 5,
        "adjusted_stance": "積極買い",
        "target_stock_criteria": "割安な高収益株を狙う。",
        "target_metrics": [
            true,
            {"bad": "dict"},
            "  PER 15倍以下  ",
            "123456789012345678901234567890",
            "ROE 10%以上",
            "利回り 3.5%以上",
            "5件目は切り捨てられる"
        ],
        "commentary": "解説"
    }"""
    mock_res = MagicMock()
    mock_res.status_code = 200
    mock_res.json.return_value = {"candidates": [{"content": {"parts": [{"text": mock_json}]}}]}

    with patch("requests.post", return_value=mock_res):
        res = service.diagnose_anomaly(month=12, anomaly_info=anomaly_info, force=True)
        assert res["error"] is False
        metrics = res["target_metrics"]
        assert len(metrics) == 4
        assert metrics[0] == "PER 15倍以下"
        assert len(metrics[1]) == 24
        assert metrics[2] == "ROE 10%以上"
        assert metrics[3] == "利回り 3.5%以上"

    # 2. target_metrics が文字列（非配列）の場合に空配列へフォールバックすること
    mock_json_str = """{"commentary": "解説", "target_metrics": "PER 15倍以下"}"""
    mock_res_str = MagicMock()
    mock_res_str.status_code = 200
    mock_res_str.json.return_value = {"candidates": [{"content": {"parts": [{"text": mock_json_str}]}}]}

    with patch("requests.post", return_value=mock_res_str):
        res_str = service.diagnose_anomaly(month=12, anomaly_info=anomaly_info, force=True)
        assert res_str["target_metrics"] == []


def test_diagnose_industry_daily_changes_no_api_key(tmp_path):
    """案件 #317: APIキー未設定時に diagnose_industry_daily_changes が NO_API_KEY を返却するか検証"""
    test_file = os.path.join(tmp_path, "no_key_policy_317.json")
    pm = InvestmentPolicyManager(filepath=test_file)
    service = LLMDiagnosisService(policy_manager=pm)
    
    with patch.dict(os.environ, {}, clear=True):
        res = service.diagnose_industry_daily_changes(daily_industry_data={})
        assert res.get("error") is True
        assert res.get("error_code") == "NO_API_KEY"


def test_diagnose_industry_daily_changes_success_and_model_fallback(policy_manager):
    """案件 #317: diagnose_industry_daily_changes の正常レスポンスとモデル取得フォールバックの検証"""
    service = LLMDiagnosisService(policy_manager=policy_manager)

    valid_json_response = json.dumps({
        "market_trend_summary": "本日の市場はハイテク主導で上昇しました。",
        "portfolio_impact_summary": "保有の情報通信株が全体を牽引しています。",
        "key_takeaway": "堅調な推移が期待されます。"
    })

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": valid_json_response}]
                }
            }
        ]
    }

    dummy_industry_data = {
        "gainers": [{"industry": "情報・通信業", "daily_change_jpy": 50000, "daily_change_rate": 1.25, "holding_count": 3}],
        "losers": [],
        "total_daily_change_jpy": 50000
    }

    with patch("requests.post", return_value=mock_response) as mock_post:
        # 1. 正常系呼び出し
        res1 = service.diagnose_industry_daily_changes(daily_industry_data=dummy_industry_data)
        assert res1.get("error") is False
        assert res1.get("market_trend_summary") == "本日の市場はハイテク主導で上昇しました。"
        assert res1.get("portfolio_impact_summary") == "保有の情報通信株が全体を牽引しています。"
        assert res1.get("key_takeaway") == "堅調な推移が期待されます。"
        assert res1.get("is_cached") is False
        assert mock_post.call_count == 1
        # モデル名がURLに含まれていることを確認
        call_url = mock_post.call_args[0][0]
        assert "gemini-flash-latest" in call_url

        # 2. キャッシュヒット
        res2 = service.diagnose_industry_daily_changes(daily_industry_data=dummy_industry_data)
        assert res2.get("error") is False
        assert res2.get("is_cached") is True
        assert mock_post.call_count == 1

        # 3. policy_manager に get_selected_model がない旧オブジェクトでも二重防衛でフォールバック動作するか
        dummy_pm = MagicMock(spec=["get_effective_api_key", "load_config"])  # get_selected_model を持たない
        dummy_pm.get_effective_api_key.return_value = "dummy_key"
        dummy_pm.load_config.return_value = {"selected_model": "invalid-model"}
        service_fallback = LLMDiagnosisService(policy_manager=dummy_pm)
        res3 = service_fallback.diagnose_industry_daily_changes(daily_industry_data=dummy_industry_data, force=True)
        assert res3.get("error") is False
        assert mock_post.call_count == 2
        call_url2 = mock_post.call_args[0][0]
        assert "gemini-flash-latest" in call_url2


def test_diagnose_industry_daily_changes_with_factors_and_confidence(policy_manager):
    """案件 #380 & #367: 下落・上昇要因の具体化、政治・政策引き金指示、市況背景理由の義務化、および確信度バッジの検証"""
    service = LLMDiagnosisService(policy_manager=policy_manager)

    mock_ai_response = json.dumps({
        "market_trend_summary": "前日の米ハイテク株安と急激な円高進行を背景に輸出関連株が軟調となった一方、日銀利上げ観測から銀行株に資金がシフトし下値を支える展開となりました。",
        "downside_factors": "大統領選を受けた民主党優勢の報道からAI半導体規制の強化懸念が浮上し、関連ハイテク株が急落しました。",
        "downside_confidence": "85%",
        "upside_factors": "円安恩恵を受ける輸送用機器や高利回り内需株に資金が流入しました。",
        "upside_confidence": 0.80,
        "portfolio_impact_summary": "半導体・化学株の下落がポートフォリオ全体を圧迫する一方、自動車株が下支えしました。",
        "key_takeaway": "政策動向を見極めつつ押し目を慎重に探る局面。"
    })

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": mock_ai_response}]
                }
            }
        ]
    }

    dummy_industry_data = {
        "gainers": [{"industry": "輸送用機器", "daily_change_jpy": 30000, "daily_change_rate": 1.5}],
        "losers": [{"industry": "電気機器", "daily_change_jpy": -80000, "daily_change_rate": -3.2}],
        "total_daily_change_jpy": -50000
    }
    dummy_top_losers = [
        {"code": "6857", "name": "アドバンテスト", "industry": "電気機器", "daily_change_jpy": -50000, "change_percent": -4.5}
    ]
    dummy_top_gainers = [
        {"code": "7203", "name": "トヨタ自動車", "industry": "輸送用機器", "daily_change_jpy": 30000, "change_percent": 1.5}
    ]
    dummy_news = [
        {"title": "米大統領選受けAI半導体規制強化の観測、東京市場でも半導体株に売り", "source": "ロイター"}
    ]

    with patch("requests.post", return_value=mock_resp) as mock_post:
        res = service.diagnose_industry_daily_changes(
            daily_industry_data=dummy_industry_data,
            top_losing_assets=dummy_top_losers,
            top_gaining_assets=dummy_top_gainers,
            news_headlines=dummy_news,
            force=True
        )

        assert res.get("error") is False
        assert "円高進行を背景に" in res.get("market_trend_summary")
        assert "大統領選" in res.get("downside_factors")
        assert res.get("downside_confidence") == 85  # "85%" -> 85
        assert res.get("upside_confidence") == 80    # 0.80 -> 80
        assert res.get("upside_factors") == "円安恩恵を受ける輸送用機器や高利回り内需株に資金が流入しました。"

        # プロンプトにニュースやトリガー指示、個別銘柄情報、市況の背景・理由義務化が含まれているか検証 (#367)
        sent_payload = mock_post.call_args[1]["json"]
        prompt_text = sent_payload["contents"][0]["parts"][0]["text"]
        assert "米大統領選受けAI半導体規制強化の観測" in prompt_text
        assert "アドバンテスト" in prompt_text
        assert "トヨタ自動車" in prompt_text
        assert "根本的な引き金" in prompt_text
        assert "AI・先端半導体輸出規制" in prompt_text
        assert "なぜ本日このような市況展開になったのか" in prompt_text
        assert "根本的な背景・理由" in prompt_text
        assert "本日のマクロ市況・セクター動向の背景・理由を含めた要約" in prompt_text
        assert "downside_confidence" in prompt_text
        assert "upside_confidence" in prompt_text

        # キャッシュキーが v3 に更新されていることの検証 (#367)
        cached_keys = list(service._industry_daily_cache.keys())
        assert any(k.startswith("industry_daily_v3_") for k in cached_keys)


@pytest.mark.parametrize("input_val, expected", [
    (85, 85),
    ("85%", 85),
    (" 90 ", 90),
    (0.80, 80),
    (0.65, 65),
    (120, 100),       # 100上限クランプ
    (-10, 0),         # 0下限クランプ
    (0, 0),
    (100, 100),
    (None, None),     # NoneはNone
    ("", None),       # 空文字はNone
    ("invalid", None) # 不正文字列はNone
])
def test_normalize_confidence_robustness(input_val, expected):
    """案件 #380: _normalize_confidence の型揺らぎ堅牢性テスト"""
    service = LLMDiagnosisService()
    assert service._normalize_confidence(input_val) == expected


def test_calculate_downside_metrics_normal():
    """案件 #303: 有配・黒字銘柄における下値参考指標の正常系算出テスト"""
    service = LLMDiagnosisService()
    stock_data = {
        "price": 2000,
        "yield": 4.0,  # 予想配当利回り 4.0% -> 予想DPS = 80円
        "pbr": 0.8,
        "bps": 2500,
        "moving_average_75": 1950,
        "moving_average_200": 1900
    }
    metrics = service._calculate_downside_metrics(stock_data)

    assert metrics["dps"] == 80.0
    assert metrics["yield_40_price"] == 2000.0
    assert metrics["yield_40_diff_pct"] == 0.0
    assert metrics["yield_45_price"] == round(80.0 / 0.045, 1)  # 1777.8
    assert metrics["yield_50_price"] == 1600.0
    assert metrics["bps"] == 2500.0
    assert metrics["bps_diff_pct"] == 25.0
    assert metrics["ma75_price"] == 1950.0
    assert metrics["ma200_price"] == 1900.0
    assert "利回り4.5%換算株価" in metrics["summary_text"]
    assert "BPS (PBR1.0倍ライン" in metrics["summary_text"]


def test_calculate_downside_metrics_zero_and_missing_data():
    """案件 #303: 無配・赤字・データ欠損時におけるゼロ除算・例外防止テスト"""
    service = LLMDiagnosisService()
    # 1. 無配・株価0円・データ欠損
    stock_empty = {
        "price": 0,
        "yield": 0,
        "pbr": None,
        "bps": None
    }
    metrics_empty = service._calculate_downside_metrics(stock_empty)
    assert metrics_empty["dps"] is None
    assert metrics_empty["yield_40_price"] is None
    assert metrics_empty["bps"] is None
    assert "算定対象外" in metrics_empty["summary_text"]

    # 2. BPSが未指定だがPBRから逆算可能な場合
    stock_pbr = {
        "price": 1000,
        "yield": "3.5%",
        "pbr": 2.0
    }
    metrics_pbr = service._calculate_downside_metrics(stock_pbr)
    assert metrics_pbr["dps"] == 35.0
    assert metrics_pbr["bps"] == 500.0  # 1000 / 2.0
    assert metrics_pbr["bps_diff_pct"] == -50.0


def test_diagnose_stock_with_dip_buying(policy_manager):
    """案件 #303: 個別銘柄診断における dip_buying_analysis のパーステスト"""
    service = LLMDiagnosisService(policy_manager=policy_manager)

    mock_llm_response = {
        "fit_level": "fit",
        "confidence_score": 90,
        "decision_label": "【強い買い（コア）】",
        "estimated_yield": "約4.2%",
        "recommended_shares": "約4株",
        "shield_and_valuation": "DOE4.0%下限、PBR0.9倍。",
        "performance_summary": "好調なEPS推移。",
        "trend_analysis": "75日線上で押し目形成中。",
        "material_exhaustion_eval": "材料出尽くし懸念なし。",
        "business_10y_eval": "安定したストックビジネス。",
        "tactical_advice": "1回あたり4株目安でナンピン買い下がり。",
        "dip_buying_analysis": {
            "level1_price": "約2,450円 (利回り4.1%)",
            "level1_rationale": "75日線サポートおよび初期押し目打診買い水準",
            "level2_price": "約2,200円 (利回り4.6%)",
            "level2_rationale": "PBR1.0倍(BPS)および利回り4.6%到達による強固な大底サポート",
            "tactical_memo": "2,450円で初期打診、2,200円でロットを倍増して買い下がり。"
        },
        "summary": "高配当かつ強固な下値支持を持つコア銘柄。"
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(mock_llm_response)}]}}]
    }

    with patch("requests.post", return_value=mock_resp):
        res = service.diagnose_stock({"code": "7164", "name": "全国保証", "price": 2500, "yield": 4.0}, force=True)
        assert res.get("error") is not True
        assert "dip_buying_analysis" in res
        dip = res["dip_buying_analysis"]
        assert "2,450円" in dip["level1_price"]
        assert "2,200円" in dip["level2_price"]
        assert "75日線サポート" in dip["level1_rationale"]
        assert "ロットを倍増" in dip["tactical_memo"]


def test_diagnose_stock_missing_dip_buying_fallback(policy_manager):
    """案件 #303: レスポンスに dip_buying_analysis が欠落していた場合のフォールバック補完テスト"""
    service = LLMDiagnosisService(policy_manager=policy_manager)

    # dip_buying_analysis がない旧形式レスポンス
    mock_old_response = {
        "fit_level": "fit",
        "confidence_score": 88,
        "decision_label": "【買い】",
        "summary": "旧形式の診断結果。"
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(mock_old_response)}]}}]
    }

    with patch("requests.post", return_value=mock_resp):
        res = service.diagnose_stock({"code": "7164", "name": "全国保証"}, force=True)
        assert res.get("error") is not True
        assert "dip_buying_analysis" in res
        dip = res["dip_buying_analysis"]
        assert dip["level1_price"] == "算出中"
        assert dip["level2_price"] == "算出中"
        assert "ナンピン" in dip["tactical_memo"]


def test_format_assets_to_pipe_lines_with_dip_metrics():
    """案件 #303: おすすめ5選用パイプフォーマットに下値目安が含まれているか検証"""
    service = LLMDiagnosisService()
    assets = [
        {
            "code": "7164",
            "name": "全国保証",
            "industry": "その他金融業",
            "price": 2500,
            "per": 12.0,
            "pbr": 0.9,
            "roe": 12.5,
            "yield": 4.0,  # DPS = 100円 -> 4.5%株価は約2,222円
            "score": 12
        }
    ]
    pipe_text = service._format_assets_to_pipe_lines(assets)
    assert "7164" in pipe_text
    assert "仕込:約2,222円" in pipe_text


# --- 案件 #304: 100銘柄分散投資ポリシーに基づく購入上限目安判定テスト ---

def test_calculate_portfolio_cap_metrics_normal():
    """総資産500万円、株価2,500円における1%, 2%, 3%の計算および株数換算検証 (#304)"""
    service = LLMDiagnosisService()
    summary = {"total_market_value": 5_000_000.0}
    metrics = service._calculate_portfolio_cap_metrics(summary, 2500.0)

    assert metrics["total_market_value"] == 5_000_000.0
    assert metrics["is_fallback"] is False
    assert metrics["cap_1pct"] == 50_000      # 500万円 × 1% = 5万円
    assert metrics["cap_2pct"] == 100_000     # 500万円 × 2% = 10万円
    assert metrics["cap_3pct"] == 150_000     # 500万円 × 3% = 15万円
    assert metrics["shares_1pct"] == 20       # 50,000 // 2500 = 20株
    assert metrics["shares_2pct"] == 40       # 100,000 // 2500 = 40株
    assert metrics["shares_3pct"] == 60       # 150,000 // 2500 = 60株
    assert "サテライト枠 (1〜2%分散目安)" in metrics["summary_text"]
    assert "コア枠 (最大3%分散目安)" in metrics["summary_text"]


def test_calculate_portfolio_cap_metrics_small_portfolio_guard():
    """総資産30万円などの小規模資産における最低エントリー下限ガード（2万・3万・5万円）検証 (#304)"""
    service = LLMDiagnosisService()
    summary = {"total_market_value": 300_000.0}
    metrics = service._calculate_portfolio_cap_metrics(summary, 1000.0)

    assert metrics["total_market_value"] == 300_000.0
    # 30万円の1%は3,000円だが最低20,000円にガード
    assert metrics["cap_1pct"] == 20_000
    # 30万円の2%は6,000円だが最低30,000円にガード
    assert metrics["cap_2pct"] == 30_000
    # 30万円の3%は9,000円だが最低50,000円にガード
    assert metrics["cap_3pct"] == 50_000
    assert metrics["shares_1pct"] == 20       # 20,000 // 1000 = 20株
    assert metrics["shares_2pct"] == 30       # 30,000 // 1000 = 30株
    assert metrics["shares_3pct"] == 50       # 50,000 // 1000 = 50株


def test_calculate_portfolio_cap_metrics_fallback():
    """総評価額が0または未設定時の安全なフォールバック（デフォルト300万円基準）検証 (#304)"""
    service = LLMDiagnosisService()
    # 空辞書かつDBにも何もないと仮定したモック
    with patch("history_manager.DB_FILE", "/non/existent/db.db"):
        metrics = service._calculate_portfolio_cap_metrics({}, 2000.0)
        assert metrics["total_market_value"] == 3_000_000.0
        assert metrics["is_fallback"] is True
        assert metrics["cap_1pct"] == 30_000  # 300万 × 1% = 3万円
        assert metrics["cap_2pct"] == 60_000  # 300万 × 2% = 6万円
        assert metrics["cap_3pct"] == 90_000  # 300万 × 3% = 9万円


def test_calculate_portfolio_cap_metrics_zero_price():
    """株価0または無効値時のゼロ除算防止・最低1株保証検証 (#304)"""
    service = LLMDiagnosisService()
    summary = {"total_market_value": 5_000_000.0}
    metrics = service._calculate_portfolio_cap_metrics(summary, 0.0)
    assert metrics["shares_1pct"] == 1
    assert metrics["shares_2pct"] == 1
    assert metrics["shares_3pct"] == 1


def test_parse_llm_json_investment_cap_compatibility():
    """旧形式やキー欠損時でもinvestment_capが自己修復・補完されるか検証 (#304)"""
    service = LLMDiagnosisService()
    # 1. 正常なinvestment_capが含まれている場合
    raw_with_cap = json.dumps({
        "fit_level": "caution",
        "decision_label": "【買い（サテライト）】",
        "investment_cap": {
            "tier": "サテライト枠 (1〜2%)",
            "cap_amount_str": "最大約10万円 (総資産の約2%)",
            "max_shares_str": "累計約40株まで",
            "allocation_plan": "1回あたり1〜2万円×最大2〜3回に限定",
            "reason": "還元ルール変更リスクがあるため上限2%に制限"
        }
    })
    parsed = service._parse_llm_json(raw_with_cap)
    assert "investment_cap" in parsed
    assert parsed["investment_cap"]["tier"] == "サテライト枠 (1〜2%)"
    assert "最大約10万円" in parsed["investment_cap"]["cap_amount_str"]

    # 2. investment_capが完全に欠落している旧キャッシュ形式の場合（fit: コア枠自己修復）
    raw_old_core = json.dumps({
        "fit_level": "fit",
        "decision_label": "【強い買い（コア）】"
    })
    parsed_old_core = service._parse_llm_json(raw_old_core)
    assert "investment_cap" in parsed_old_core
    assert "コア枠" in parsed_old_core["investment_cap"]["tier"]
    assert "最大約15万円" in parsed_old_core["investment_cap"]["cap_amount_str"]

    # 3. investment_capが完全に欠落している旧キャッシュ形式の場合（caution: サテライト枠自己修復）
    raw_old_sat = json.dumps({
        "fit_level": "caution",
        "decision_label": "【買い（サテライト）】"
    })
    parsed_old_sat = service._parse_llm_json(raw_old_sat)
    assert "investment_cap" in parsed_old_sat
    assert "サテライト枠" in parsed_old_sat["investment_cap"]["tier"]
    assert "最大約5万〜10万円" in parsed_old_sat["investment_cap"]["cap_amount_str"]


def test_diagnose_stock_prompt_contains_cap_metrics():
    """_build_prompt に100銘柄分散投資ポリシーに基づく購入上限指標が含まれるか検証 (#304)"""
    service = LLMDiagnosisService()
    stock_data = {
        "code": "7164",
        "name": "全国保証",
        "price": 2500
    }
    summary = {"total_market_value": 10_000_000.0}
    prompt = service._build_prompt(stock_data, summary, "投資方針テスト")

    assert "100銘柄分散投資ポリシーに基づく購入上限参考指標:" in prompt
    assert "ポートフォリオ総評価額: 約 10,000,000 円" in prompt
    assert "サテライト枠 (1〜2%分散目安)" in prompt
    assert "コア枠 (最大3%分散目安)" in prompt
    assert "investment_cap" in prompt


@patch("requests.post")
def test_filtered_recommendations_cap_str_and_fallback(mock_post):
    """おすすめ5選において investment_cap_str が正常にパース・補完されるか検証 (#304)"""
    service = LLMDiagnosisService()
    service.policy_manager.get_effective_api_key = MagicMock(return_value="AIzaSyDummyKey")

    assets = [
        {"code": "7164", "name": "全国保証", "industry": "その他金融業", "price": 2500, "yield": 4.0},
        {"code": "6200", "name": "インソース", "industry": "サービス業", "price": 800, "yield": 4.2}
    ]

    mock_llm_output = {
        "recommendations": [
            {
                "rank": 1,
                "code": "7164",
                "name": "全国保証",
                "industry": "その他金融業",
                "dividend_yield_str": "4.0%",
                "target_buy_price": "約2,222円 (利回り4.5%)",
                "investment_cap_str": "最大約15万円 (総資産の約3%)",
                "role_badge": "【コア枠】新規分散",
                "fit_score": 95,
                "fit_stars": "★★★★★",
                "rationale": "累進配当の盾が強力",
                "risk_factor": "特になし",
                "portfolio_advice": "上限まで買い下がり推奨"
            },
            {
                "rank": 2,
                "code": "6200",
                "name": "インソース",
                "industry": "サービス業",
                "dividend_yield_str": "4.2%",
                "target_buy_price": "約750円",
                # investment_cap_str 欠落時のフォールバックテスト
                "role_badge": "【サテライト枠】新規分散",
                "fit_score": 80,
                "fit_stars": "★★★★☆",
                "rationale": "高ROEだが還元ルール変更リスクあり",
                "risk_factor": "配当性向の戻り",
                "portfolio_advice": "上限1〜2%に限定"
            }
        ],
        "overall_summary": "100銘柄分散投資に合致した選定です。"
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(mock_llm_output)}]}}]
    }
    mock_post.return_value = mock_resp

    summary = {"total_market_value": 5_000_000.0}
    res = service.diagnose_filtered_recommendations(assets, portfolio_summary=summary, force=True)

    assert res.get("error") is not True
    recs = res.get("recommendations", [])
    assert len(recs) == 2
    assert recs[0]["investment_cap_str"] == "最大約15万円 (総資産の約3%)"
    # 欠落していた2件目はサテライト枠として上限約100,000円（約1〜2%）にフォールバック補完される
    assert "上限: 約100,000円 (約1〜2%)" in recs[1]["investment_cap_str"]


# ==============================================================================
# Issue #382: AIおすすめ5選における仕込み目標株価の現在値逆転解消テスト
# ==============================================================================

def test_calculate_target_buy_price_hint_tiers():
    """案件 #382: 利回り帯別の仕込み目標株価算出と、いかなる場合も現在値以下となることの検証"""
    service = LLMDiagnosisService()

    # 1. 低利回り銘柄 (利回り2.0%, 株価2,000円, DPS=40円)
    stock_low = {"code": "7011", "name": "低利回り株", "price": 2000, "yield": 2.0, "dps": 40}
    hint_low = service._calculate_target_buy_price_hint(stock_low)
    assert "約1,000円" in hint_low or "利回り4.0%" in hint_low
    # 数値抽出して現在値以下であることを検証
    m = re.search(r'約?([\d,]+)円', hint_low)
    assert m and float(m.group(1).replace(',', '')) <= 2000

    # 2. 標準利回り銘柄 (利回り4.1%, 株価1,000円, DPS=41円)
    stock_mid = {"code": "8593", "name": "標準高配当株", "price": 1000, "yield": 4.1, "dps": 41}
    hint_mid = service._calculate_target_buy_price_hint(stock_mid)
    assert "約911円" in hint_mid
    assert "利回り4.5%" in hint_mid
    m = re.search(r'約?([\d,]+)円', hint_mid)
    assert m and float(m.group(1).replace(',', '')) <= 1000

    # 3. 高利回り銘柄 (VTホールディングス実例: 利回り4.94%, 株価486円, DPS=24円)
    # ※修正前は利回り4.5%換算で約533円と現在値を超えていた
    stock_vt = {"code": "7593", "name": "VTホールディングス", "price": 486, "yield": 4.94, "dps": 24}
    hint_vt = service._calculate_target_buy_price_hint(stock_vt)
    m_vt = re.search(r'約?([\d,]+)円', hint_vt)
    assert m_vt is not None
    parsed_vt = float(m_vt.group(1).replace(',', ''))
    assert parsed_vt <= 486  # 必ず現在株価486円以下！
    assert "533" not in hint_vt
    assert "5.0%" in hint_vt or "現在値水準" in hint_vt

    # 4. 超高利回り銘柄 (UBE実例: 利回り5.10%, 株価3,138円, DPS=160円)
    # ※修正前は利回り4.5%換算で約3,556円と現在値を超えていた
    stock_ube = {"code": "4208", "name": "UBE", "price": 3138, "yield": 5.10, "dps": 160}
    hint_ube = service._calculate_target_buy_price_hint(stock_ube)
    m_ube = re.search(r'約?([\d,]+)円', hint_ube)
    assert m_ube is not None
    parsed_ube = float(m_ube.group(1).replace(',', ''))
    assert parsed_ube <= 3138  # 必ず現在株価3,138円以下！
    assert "3,556" not in hint_ube
    assert "5.5%" in hint_ube or "現在値水準" in hint_ube

    # 5. 株価0・無配・データ欠損ケース
    stock_zero = {"code": "9999", "name": "欠損株", "price": 0, "yield": "N/A"}
    assert "現在値近辺で打診買い" in service._calculate_target_buy_price_hint(stock_zero)


@patch("requests.post")
def test_filtered_recommendations_target_price_sanitization(mock_post, policy_manager):
    """案件 #382: Geminiが現在値を超える仕込み株価を出力した場合の自動サニタイズ（強制補正）テスト"""
    service = LLMDiagnosisService(policy_manager=policy_manager)

    assets = [
        {"code": "7593", "name": "VTホールディングス", "price": 486, "yield": 4.94, "dps": 24, "industry": "小売業", "pbr": 0.8},
        {"code": "4208", "name": "UBE", "price": 3138, "yield": 5.10, "dps": 160, "industry": "化学", "pbr": 0.69}
    ]

    # Geminiが誤って現在値を超える仕込み株価を返却してきたモック
    mock_llm_output = {
        "recommendations": [
            {
                "rank": 1,
                "code": "7593",
                "name": "VTホールディングス",
                "target_buy_price": "仕込み目標株価: 約533円",  # 現在値486円を超過！
                "role_badge": "【コア枠】"
            },
            {
                "rank": 2,
                "code": "4208",
                "name": "UBE",
                "target_buy_price": "約3,556円 (利回り4.5%)",     # 現在値3,138円を超過！
                "role_badge": "【高利回りブースター】"
            }
        ]
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(mock_llm_output)}]}}]
    }
    mock_post.return_value = mock_resp

    res = service.diagnose_filtered_recommendations(assets, force=True)
    recs = res.get("recommendations", [])
    assert len(recs) == 2

    # 1件目 (VTホールディングス: 現在値486円) -> 533円はサニタイズされて486円以下になる
    target_1 = recs[0]["target_buy_price"]
    assert "533" not in target_1
    m1 = re.search(r'約?([\d,]+)円', target_1)
    assert m1 and float(m1.group(1).replace(',', '')) <= 486

    # 2件目 (UBE: 現在値3,138円) -> 3,556円はサニタイズされて3,138円以下になる
    target_2 = recs[1]["target_buy_price"]
    assert "3,556" not in target_2
    m2 = re.search(r'約?([\d,]+)円', target_2)
    assert m2 and float(m2.group(1).replace(',', '')) <= 3138

    # キャッシュヒット時にもサニタイズが維持されることを検証
    res_cached = service.diagnose_filtered_recommendations(assets, force=False)
    assert res_cached.get("is_cached") is True
    assert "533" not in res_cached["recommendations"][0]["target_buy_price"]
    assert "3,556" not in res_cached["recommendations"][1]["target_buy_price"]


@patch("requests.post")
def test_filtered_recommendations_target_price_fallback_for_high_yield(mock_post, policy_manager):
    """案件 #382: Geminiがtarget_buy_priceを出力しなかった場合のフォールバックでも高利回り株が現在値以下となるテスト"""
    service = LLMDiagnosisService(policy_manager=policy_manager)

    assets = [
        {"code": "7593", "name": "VTホールディングス", "price": 486, "yield": 4.94, "dps": 24, "industry": "小売業", "pbr": 0.8}
    ]

    mock_llm_output = {
        "recommendations": [
            {
                "rank": 1,
                "code": "7593",
                "name": "VTホールディングス",
                "role_badge": "【コア枠】"
                # target_buy_price は欠落
            }
        ]
    }

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [{"content": {"parts": [{"text": json.dumps(mock_llm_output)}]}}]
    }
    mock_post.return_value = mock_resp

    res = service.diagnose_filtered_recommendations(assets, force=True)
    recs = res.get("recommendations", [])
    assert len(recs) == 1
    target = recs[0]["target_buy_price"]
    # 欠落時でも新ヘルパーにより現在値486円以下に補完される
    m = re.search(r'約?([\d,]+)円', target)
    assert m and float(m.group(1).replace(',', '')) <= 486
    assert "533" not in target


# ==============================================================================
# Issue #372: Gemini API 503過負荷リトライおよびローリングエイリアス相互フォールバックテスト
# ==============================================================================

@patch("time.sleep")
@patch("requests.post")
def test_gemini_503_retry_and_fallback_success(mock_post, mock_sleep, policy_manager):
    """
    初回モデル（gemini-flash-lite-latest）で 503 High Demand が2回連続発生した後、
    自動的に代替ローリングエイリアス（gemini-flash-latest）にフォールバックして成功するテスト
    """
    policy_manager.save_config(selected_model="gemini-flash-lite-latest")
    service = LLMDiagnosisService(policy_manager=policy_manager)

    # 1〜2回目は 503 (High Demand)
    resp_503 = MagicMock()
    resp_503.status_code = 503
    resp_503.text = json.dumps({"error": {"code": 503, "message": "This model is currently experiencing high demand."}})

    # 3回目（代替モデル gemini-flash-latest）は 200 成功
    resp_200 = MagicMock()
    resp_200.status_code = 200
    resp_200.json.return_value = {
        "candidates": [{
            "content": {"parts": [{"text": json.dumps({
                "fit_level": "fit",
                "confidence_score": 85,
                "decision_label": "【買い（サテライト）】",
                "estimated_yield": "約3.8%",
                "recommended_shares": "約5株",
                "shield_and_valuation": "良好",
                "business_10y_eval": "安定",
                "tactical_advice": "打診買い",
                "summary": "テスト成功"
            })}]}
        }]
    }

    mock_post.side_effect = [resp_503, resp_503, resp_200]

    stock_data = {"code": "7203", "name": "トヨタ自動車", "price": 2800}
    res = service.diagnose_stock(stock_data, force=True)

    assert res.get("error") is not True
    assert res.get("model_used") == "gemini-flash-latest"
    assert res.get("fallback_occurred") is True
    # 503でリトライしたため time.sleep(1.0) が呼ばれたこと
    mock_sleep.assert_called_with(1.0)
    # 合計3回 post が呼ばれたこと (liteで2回, flashで1回)
    assert mock_post.call_count == 3
    # 3回目のURLに代替モデル名 gemini-flash-latest が含まれていること
    third_call_url = mock_post.call_args_list[2][0][0]
    assert "models/gemini-flash-latest:generateContent" in third_call_url


@patch("time.sleep")
@patch("requests.post")
def test_gemini_429_rate_limit_retry_success(mock_post, mock_sleep, policy_manager):
    """
    初回 429 (Rate Limit) 発生後、1回のリトライ（バックオフ）で成功するテスト
    """
    service = LLMDiagnosisService(policy_manager=policy_manager)

    resp_429 = MagicMock()
    resp_429.status_code = 429
    resp_429.text = "Rate Limit Exceeded"

    resp_200 = MagicMock()
    resp_200.status_code = 200
    resp_200.json.return_value = {
        "candidates": [{
            "content": {"parts": [{"text": json.dumps({
                "fit_level": "fit",
                "confidence_score": 90,
                "decision_label": "【強い買い（コア）】",
                "estimated_yield": "約4.0%",
                "recommended_shares": "約4株",
                "shield_and_valuation": "良好",
                "business_10y_eval": "安定",
                "tactical_advice": "買い",
                "summary": "リトライ成功"
            })}]}
        }]
    }

    mock_post.side_effect = [resp_429, resp_200]

    res = service.diagnose_stock({"code": "9432", "name": "NTT", "price": 160}, force=True)
    assert res.get("error") is not True
    assert mock_post.call_count == 2
    mock_sleep.assert_called_once_with(1.0)


@patch("time.sleep")
@patch("requests.post")
def test_gemini_400_invalid_key_no_retry(mock_post, mock_sleep, policy_manager):
    """
    400 (APIキー無効) エラー時はリトライやフォールバックを行わず即座に終了するテスト
    """
    service = LLMDiagnosisService(policy_manager=policy_manager)

    resp_400 = MagicMock()
    resp_400.status_code = 400
    resp_400.json.return_value = {"error": {"message": "API key not valid. Please pass a valid API key."}}
    mock_post.return_value = resp_400

    res = service.diagnose_stock({"code": "7203", "name": "トヨタ自動車"}, force=True)
    assert res.get("error") is True
    assert res.get("error_code") == "INVALID_API_KEY"
    # リトライや待機が一切行われないこと
    assert mock_post.call_count == 1
    mock_sleep.assert_not_called()


@patch("time.sleep")
@patch("requests.post")
def test_gemini_all_models_fail_returns_clear_error(mock_post, mock_sleep, policy_manager):
    """
    全ローリングエイリアス（両モデルとも）で 503 が続いた場合、適切なエラーメッセージが返却されるテスト
    """
    service = LLMDiagnosisService(policy_manager=policy_manager)

    resp_503 = MagicMock()
    resp_503.status_code = 503
    resp_503.text = json.dumps({"error": {"code": 503, "message": "This model is currently experiencing high demand."}})
    mock_post.return_value = resp_503

    res = service.diagnose_stock({"code": "7203", "name": "トヨタ自動車"}, force=True)
    assert res.get("error") is True
    assert res.get("error_code") == "HTTP_503"
    assert "高負荷状態" in res.get("message", "")
    # 2モデル × 2試行 = 合計4回呼び出されること
    assert mock_post.call_count == 4


@patch("requests.post")
def test_gemini_api_key_sanitized_in_errors(mock_post, policy_manager):
    """
    通信エラーや例外発生時、エラーメッセージ内に生の API Key が露出せずマスキングされるテスト
    """
    raw_key = "AIzaSyD_SECRET_KEY_9999"
    policy_manager.save_config(api_key=raw_key)
    service = LLMDiagnosisService(policy_manager=policy_manager)

    import requests
    # URLに生キーが含まれた例外を発生させる
    mock_post.side_effect = requests.exceptions.RequestException(
        f"Failed to connect to https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent?key={raw_key}"
    )

    res = service.diagnose_stock({"code": "7203", "name": "トヨタ自動車"}, force=True)
    assert res.get("error") is True
    assert raw_key not in res.get("message", "")
    assert "key=***" in res.get("message", "")










def test_concentration_flag_prompts_and_cache_issue399(policy_manager):
    """Issue #399: diagnose_stock・パイプフォーマット・おすすめ5選キャッシュキーの上限超過対応検証"""
    policy_manager.save_config(api_key="test_api_key_dummy_399", max_stock_allocation_pct=3.0)
    service = LLMDiagnosisService(policy_manager=policy_manager)

    # 1. _format_assets_to_pipe_lines に資産比と超過警告マークが出力されること
    pipe_str = service._format_assets_to_pipe_lines([
        {"code": "8306", "name": "三菱UFJ", "portfolio_weight_pct": 4.5, "is_over_limit": True, "holding_quantity": 200, "dividend_contribution": 5.0},
        {"code": "9432", "name": "NTT", "portfolio_weight_pct": 1.2, "is_over_limit": False, "holding_quantity": 100, "dividend_contribution": 2.0}
    ])
    assert "資産比:4.5%[上限超過⚠️]" in pipe_str
    assert "資産比:1.2%" in pipe_str

    # 2. diagnose_stock のプロンプトに集中投資アラートが含まれ、上限超過フラグ変化時はキャッシュをバイパスすること
    mock_json = '{"fit_level": "caution", "confidence_score": 70, "decision_label": "【買い増し非推奨】", "summary": "上限超過"}'
    mock_res = MagicMock()
    mock_res.status_code = 200
    mock_res.json.return_value = {"candidates": [{"content": {"parts": [{"text": mock_json}]}}]}

    stock_data = {"code": "8306", "name": "三菱UFJ", "asset_type": "jp_stock", "price": 2000}
    flag_ok = {"is_over_limit": False, "current_ratio_pct": 2.0, "max_ratio_pct": 3.0, "holding_market_value": 200000, "total_assets": 10000000}
    flag_over = {"is_over_limit": True, "current_ratio_pct": 4.5, "max_ratio_pct": 3.0, "holding_market_value": 450000, "total_assets": 10000000}

    with patch("requests.post", return_value=mock_res) as mock_post:
        # 初回 (上限内)
        r1 = service.diagnose_stock(stock_data, {"total_market_value": 10000000}, concentration_flag=flag_ok)
        assert r1["concentration_flag"]["is_over_limit"] is False
        assert mock_post.call_count == 1

        # 2回目 (上限超過に変化 → キャッシュヒットせず再評価され、プロンプトに警告が入る)
        r2 = service.diagnose_stock(stock_data, {"total_market_value": 10000000}, concentration_flag=flag_over)
        assert r2["concentration_flag"]["is_over_limit"] is True
        assert mock_post.call_count == 2
        prompt_sent = mock_post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        assert "集中投資アラート" in prompt_sent
        assert "4.5%" in prompt_sent


def test_anomaly_context_prompts_and_cache_issue403(policy_manager):
    """Issue #403: diagnose_stock および diagnose_filtered_recommendations へのアノマリープロンプト注入・キャッシュ分離検証"""
    policy_manager.save_config(api_key="test_api_key_dummy_403")
    service = LLMDiagnosisService(policy_manager=policy_manager)

    anom_active = {
        "month": 4,
        "title": "新年度相場",
        "score": 85,
        "stance": "active_buy",
        "stance_label": "🟢 積極買い・好機",
        "target_criteria": "積極買いが有効。",
        "target_metrics": ["PER 20倍以下", "ROE 10%以上"]
    }
    anom_cautious = {
        "month": 5,
        "title": "Sell in May",
        "score": 35,
        "stance": "cautious_defense",
        "stance_label": "🔴 購入控えめ・厳選ディフェンス",
        "target_criteria": "購入控えめ：割安株のみ厳選。",
        "target_metrics": ["PER 12倍以下", "PBR 1.0倍以下"]
    }

    mock_json = '{"fit_level": "fit", "confidence_score": 80, "decision_label": "【買い】", "summary": "OK"}'
    mock_res = MagicMock()
    mock_res.status_code = 200
    mock_res.json.return_value = {"candidates": [{"content": {"parts": [{"text": mock_json}]}}]}
    stock_data = {"code": "7203", "name": "トヨタ", "asset_type": "jp_stock", "price": 2500}

    with patch("requests.post", return_value=mock_res) as mock_post:
        r1 = service.diagnose_stock(stock_data, {"total_market_value": 10000000}, anomaly_context=anom_active)
        assert r1["anomaly_context"]["month"] == 4
        assert mock_post.call_count == 1

        # 月・スタンスが変化 → キャッシュヒットせず再評価され、警戒指示がプロンプトに入る
        r2 = service.diagnose_stock(stock_data, {"total_market_value": 10000000}, anomaly_context=anom_cautious)
        assert r2["anomaly_context"]["month"] == 5
        assert mock_post.call_count == 2
        prompt_sent = mock_post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        assert "5月" in prompt_sent
        assert "35%" in prompt_sent
        assert "PER 12倍以下" in prompt_sent
        assert "第2岩盤ライン" in prompt_sent

    # diagnose_filtered_recommendations でのプロンプト・キャッシュ分離検証
    rec_json = '{"recommendations": [{"rank": 1, "code": "7203", "name": "トヨタ"}], "overall_summary": "総評"}'
    mock_rec_res = MagicMock()
    mock_rec_res.status_code = 200
    mock_rec_res.json.return_value = {"candidates": [{"content": {"parts": [{"text": rec_json}]}}]}

    with patch("requests.post", return_value=mock_rec_res) as mock_post_rec:
        service.diagnose_filtered_recommendations([stock_data], anomaly_context=anom_active)
        assert mock_post_rec.call_count == 1
        service.diagnose_filtered_recommendations([stock_data], anomaly_context=anom_cautious)
        assert mock_post_rec.call_count == 2
        rec_prompt = mock_post_rec.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        assert "今月の投資アノマリー・季節性環境" in rec_prompt
        assert "PER 12倍以下" in rec_prompt


def test_sector_concentration_prompt_and_cache_issue405(policy_manager):
    """Issue #405: 業種集中アラートのプロンプト注入・キャッシュ分離検証"""
    policy_manager.save_config(api_key="test_api_key_dummy_405", max_sector_allocation_pct=15.0)
    service = LLMDiagnosisService(policy_manager=policy_manager)

    # 1. パイプフォーマットに業種比が出力されること
    pipe_str = service._format_assets_to_pipe_lines([
        {"code": "8306", "name": "三菱UFJ", "sector_weight_pct": 22.5, "is_sector_over_limit": True},
        {"code": "9432", "name": "NTT", "sector_weight_pct": 3.0, "is_sector_over_limit": False}
    ])
    assert "業種比:22.5%[超過⚠️]" in pipe_str
    assert "業種比:3.0%" in pipe_str

    # 2. diagnose_stock で業種集中超過時にキャッシュバイパス＆アラート注入されること
    mock_json = '{"fit_level": "caution", "confidence_score": 70, "decision_label": "【分散配慮】", "summary": "OK"}'
    mock_res = MagicMock()
    mock_res.status_code = 200
    mock_res.json.return_value = {"candidates": [{"content": {"parts": [{"text": mock_json}]}}]}
    stock_data = {"code": "8306", "name": "三菱UFJ", "asset_type": "jp_stock", "price": 2000}

    sec_ok = {"sector_name": "銀行業", "is_over_limit": False, "current_ratio_pct": 10.0, "max_ratio_pct": 15.0, "sector_market_value": 1000000}
    sec_over = {"sector_name": "銀行業", "is_over_limit": True, "current_ratio_pct": 22.0, "max_ratio_pct": 15.0, "sector_market_value": 2200000}

    with patch("requests.post", return_value=mock_res) as mock_post:
        r1 = service.diagnose_stock(stock_data, {"total_market_value": 10000000}, sector_concentration_flag=sec_ok)
        assert r1["sector_concentration_flag"]["is_over_limit"] is False
        assert mock_post.call_count == 1

        r2 = service.diagnose_stock(stock_data, {"total_market_value": 10000000}, sector_concentration_flag=sec_over)
        assert r2["sector_concentration_flag"]["is_over_limit"] is True
        assert mock_post.call_count == 2
        prompt_sent = mock_post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        assert "業種（セクター）集中アラート" in prompt_sent
        assert "銀行業" in prompt_sent
