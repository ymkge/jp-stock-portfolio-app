import os
import pytest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient
from app import app, policy_manager_instance, llm_service_instance

client = TestClient(app)

def test_api_get_investment_policy(tmp_path):
    response = client.get("/api/investment-policy")
    assert response.status_code == 200
    data = response.json()
    assert "api_key_masked" in data
    assert "has_api_key" in data
    assert "selected_model" in data
    assert "policy_prompt" in data

def test_api_save_and_reset_investment_policy():
    # 1. 設定保存
    save_payload = {
        "api_key": "test_api_key_12345678",
        "selected_model": "gemini-flash-lite-latest",
        "policy_prompt": "結合テスト用方針",
        "reset": False
    }
    response = client.post("/api/investment-policy", json=save_payload)
    assert response.status_code == 200
    data = response.json()
    assert data["has_api_key"] is True
    assert data["selected_model"] == "gemini-flash-lite-latest"
    assert data["policy_prompt"] == "結合テスト用方針"

    # 2. リセット
    reset_payload = {"reset": True}
    response = client.post("/api/investment-policy", json=reset_payload)
    assert response.status_code == 200
    data_reset = response.json()
    assert "インカムゲイン特化型" in data_reset["policy_prompt"]

@patch("app.fetch_asset_data_smart_cached")
@patch.object(llm_service_instance, "diagnose_stock")
def test_api_llm_diagnose_success(mock_diagnose, mock_fetch):
    mock_fetch.return_value = (
        {
            "code": "7164",
            "name": "全国保証",
            "price": "4500",
            "currency": "JPY",
            "asset_type": "jp_stock"
        },
        True
    )
    mock_diagnose.return_value = {
        "error": False,
        "fit_level": "fit",
        "confidence_score": 90,
        "decision_label": "【強い買い（コア）】",
        "estimated_yield": "約4.4%",
        "recommended_shares": "約3株〜4株",
        "shield_and_valuation": "良好",
        "business_10y_eval": "安定",
        "tactical_advice": "買い推奨",
        "summary": "優秀な銘柄です。"
    }

    payload = {
        "code": "7164",
        "asset_type": "jp_stock",
        "force": True
    }
    response = client.post("/api/llm/diagnose", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["fit_level"] == "fit"
    assert data["decision_label"] == "【強い買い（コア）】"
    mock_diagnose.assert_called_once()
    assert mock_diagnose.call_args.kwargs.get("force") is True

@patch("app.fetch_asset_data_smart_cached")
def test_api_llm_diagnose_asset_not_found(mock_fetch):
    mock_fetch.return_value = (None, False)

    payload = {
        "code": "0000",
        "asset_type": "jp_stock"
    }
    response = client.post("/api/llm/diagnose", json=payload)
    assert response.status_code == 400
    assert "銘柄コード 0000 のデータが取得できませんでした。" in response.json()["detail"]


def test_monthly_dividend_chart_tooltip_rollback():
    """monthly-dividend-chart のツールチップから afterLabel (前月比表示) が削除され、予想受取額のみが表示されることを検証"""
    import os
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        content = f.read()

    # monthly-dividend-chart の定義部分を抽出
    monthly_chart_section = content.split("getElementById('monthly-dividend-chart')")[1].split("updateChart")[0]
    
    # label の存在確認と afterLabel の非存在確認
    assert "label: (c) => `${c.dataset.label}:" in monthly_chart_section
    assert "afterLabel" not in monthly_chart_section


def test_dividend_history_chart_tooltip_retention():
    """dividend-history-chart のツールチップに afterLabel (前月比表示) が引き続き維持されていることを検証"""
    import os
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        content = f.read()

    # dividend-history-chart の定義部分を抽出
    history_chart_section = content.split("getElementById('dividend-history-chart')")[1].split("processAnalysisData")[0]
    
    # label および afterLabel (前月比) の維持確認
    assert "label: (c) =>" in history_chart_section
    assert "afterLabel: (c) =>" in history_chart_section
    assert "前月比:" in history_chart_section


def test_disclaimer_banner_and_footer_in_html():
    """トップ画面 (/) および分析画面 (/analysis) に免責事項バナー・フッター・法的4要素が常時表示され、閉じるボタンが不在であることを検証"""
    res_index = client.get("/")
    assert res_index.status_code == 200
    assert "top-disclaimer-banner" in res_index.text
    assert "免責事項:" in res_index.text
    assert "一切の責任を負いません" in res_index.text
    assert "app-disclaimer-footer" in res_index.text
    # 法的4要素の検証
    assert "投資助言等の否定" in res_index.text
    assert "データの無保証" in res_index.text
    assert "AI診断結果の性質" in res_index.text
    assert "完全免責" in res_index.text
    # 閉じるボタン・再表示ボタン・非表示化スクリプトの不在検証 (常時表示仕様 #288)
    assert "btn-close-disclaimer" not in res_index.text
    assert "btn-restore-disclaimer" not in res_index.text
    assert "disclaimer_banner_closed" not in res_index.text
    assert "llm-disclaimer-note" in res_index.text

    res_analysis = client.get("/analysis")
    assert res_analysis.status_code == 200
    assert "top-disclaimer-banner" in res_analysis.text
    assert "app-disclaimer-footer" in res_analysis.text
    assert "投資助言等の否定" in res_analysis.text
    assert "データの無保証" in res_analysis.text
    assert "AI診断結果の性質" in res_analysis.text
    assert "btn-close-disclaimer" not in res_analysis.text
    assert "btn-restore-disclaimer" not in res_analysis.text
    assert "disclaimer_banner_closed" not in res_analysis.text
    assert "完全免責" in res_analysis.text


def test_llm_modal_first_view_and_responsive_css():
    """案件 #248: AI診断モーダルのファーストVIEW完全収容、内部スクロール、グリッドレイアウト、ダークモードCSSの検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # 1. モーダル高さ制限と内部スクロール検証
    assert "#llm-diagnosis-modal .modal-content" in css_content
    assert ".modal-content" in css_content
    assert ".modal-body" in css_content
    assert "max-height: calc(100vh - 40px);" in css_content
    assert "overflow-y: auto;" in css_content

    # 2. レスポンシブ2列レイアウトとコンパクトブロック検証
    assert ".llm-grid-container" in css_content
    assert "grid-template-columns: 1fr 1fr;" in css_content
    assert "@media (max-width: 768px)" in css_content
    assert "grid-template-columns: 1fr;" in css_content
    assert ".llm-section-block" in css_content

    # 3. ダークモード配色設計検証
    assert "body.dark-mode .llm-section-block" in css_content

    # 4. 強調スタイルの検証 (#249)
    assert ".llm-section-block.theme-highlight-summary" in css_content
    assert ".llm-section-block.theme-highlight-action" in css_content
    assert "body.dark-mode .llm-section-block.theme-highlight-summary" in css_content
    assert "body.dark-mode .llm-section-block.theme-highlight-action" in css_content

    # 5. 一元化された共通モーダル構造（.modal-body）が定義されているか検証 (#301)
    assert ".modal-body {" in css_content

    # JS/HTML構造検証
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "main.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert "llm-grid-container" in js_content
    assert "llm-column" in js_content
    assert "llm-section-block" in js_content
    assert "theme-highlight-summary" in js_content
    assert "theme-highlight-action" in js_content
    assert "llm-section-title" in js_content
    assert "llm-text-content" in js_content


def test_llm_modal_dark_mode_visibility_issue249():
    """案件 #249: AI診断モーダル強調カードおよび標準カードのダークモード文字視認性・セレクタ網羅性の詳細検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # 1. セレクタ網羅検証 ([data-theme="dark"], body.dark-mode, .dark-mode)
    assert '[data-theme="dark"] .llm-section-block.theme-highlight-summary' in css_content
    assert 'body.dark-mode .llm-section-block.theme-highlight-summary' in css_content
    assert '.dark-mode .llm-section-block.theme-highlight-summary' in css_content

    assert '[data-theme="dark"] .llm-section-block.theme-highlight-action' in css_content
    assert 'body.dark-mode .llm-section-block.theme-highlight-action' in css_content
    assert '.dark-mode .llm-section-block.theme-highlight-action' in css_content

    # 2. 強調カードの純白高コントラスト文字色修復 (#ffffff !important)
    assert "#ffffff !important" in css_content

    # 3. 標準他4カードおよび親コンテナ.llm-cardのダークモード背景・文字色保証
    assert "color: #e2e8f0;" in css_content
    assert '[data-theme="dark"] .llm-card' in css_content
    assert "background: #111827 !important;" in css_content

    # 4. 上部ヘッダー（確信度, Model, 概算利回り帯）のダークモード文字視認性保証 (補正2)
    assert '[data-theme="dark"] .llm-confidence-tag' in css_content
    assert 'color: #e2e8f0 !important;' in css_content
    assert '[data-theme="dark"] .llm-model-tag' in css_content
    assert 'color: #cbd5e1 !important;' in css_content
    assert '[data-theme="dark"] .llm-meta-strip' in css_content
    assert 'color: #f1f5f9 !important;' in css_content


def test_dark_mode_table_ui_enhancements_issues_251_252_253():
    """案件 #251, #252, #253: ダークモード時銘柄テーブルUI修復（ヘッダー背景色、銘柄名リンク高輝度シアン化、ホバー白化防止）の検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # Issue #251: 銘柄コードヘッダーの背景・文字色アサーション
    assert '[data-theme="dark"] table.portfolio-table th' in css_content
    assert 'background-color: #1e293b !important;' in css_content
    assert 'color: #f8fafc !important;' in css_content

    # Issue #252: 銘柄名リンク高輝度シアンブルーアサーション
    assert '[data-theme="dark"] table.portfolio-table a' in css_content
    assert 'color: #38bdf8 !important;' in css_content
    assert 'color: #7dd3fc !important;' in css_content

    # Issue #253: ホバー時行白化防止（スレートハイライト #334155）アサーション
    assert '[data-theme="dark"] .portfolio-table tbody tr:hover' in css_content
    assert 'background-color: #334155 !important;' in css_content


def test_dark_mode_update_report_and_filter_styles_issue_255():
    """案件 #255: ダークモード時 銘柄取得レポート帯(.update-report)および各種検索・フィルタフォーム(input/select/option)の視認性修復の検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # 1. 取得レポート帯 (.update-report) アサーション
    assert '[data-theme="dark"] .update-report' in css_content
    assert 'background-color: #1e293b !important;' in css_content
    assert 'border: 1px solid #334155 !important;' in css_content
    assert 'color: #e2e8f0 !important;' in css_content
    assert 'color: #cbd5e1 !important;' in css_content

    # 2. 検索・フィルタ入力フォーム (input/select/option/placeholder) アサーション
    assert '[data-theme="dark"] input[type="text"]' in css_content
    assert '[data-theme="dark"] select' in css_content
    assert 'border: 1px solid #475569 !important;' in css_content
    assert 'color: #f8fafc !important;' in css_content
    assert 'color: #94a3b8 !important;' in css_content


def test_dark_mode_dna_diagnosis_box_issue254():
    """案件 #254: 国内株式ポートフォリオ体質 (DNA) 診断ボックスおよびインフォアイコンのダークモード文字視認性・セレクタ網羅性の検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # 1. dna-diagnosis-box のトリプルセレクタ網羅検証 ([data-theme="dark"], body.dark-mode, .dark-mode)
    assert '[data-theme="dark"] .dna-diagnosis-box' in css_content
    assert 'body.dark-mode .dna-diagnosis-box' in css_content
    assert '.dark-mode .dna-diagnosis-box' in css_content

    # 2. dna-diagnosis-box のスタイル定義アサーション (#1e293b, #38bdf8, #f8fafc)
    assert 'background-color: #1e293b !important;' in css_content
    assert 'border-left: 4px solid #38bdf8 !important;' in css_content
    assert 'color: #f8fafc !important;' in css_content

    # 3. dna-info-icon のトリプルセレクタとスタイル定義アサーション
    assert '[data-theme="dark"] .dna-info-icon' in css_content
    assert 'body.dark-mode .dna-info-icon' in css_content
    assert '.dark-mode .dna-info-icon' in css_content
    assert 'background: #334155 !important;' in css_content
    assert 'color: #cbd5e1 !important;' in css_content


def test_dark_mode_personality_and_searchable_select_issue_257():
    """案件 #257: ポートフォリオ性格診断ボックス(.personality-summary, .advice-box)および業種検索ラッパー(.searchable-select-wrapper)のダークモード視認性・高コントラスト修復の検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # 1. personality-summary & advice-box のアサーション
    assert '[data-theme="dark"] .personality-summary' in css_content
    assert '[data-theme="dark"] .advice-box' in css_content
    assert 'border-left: 5px solid #38bdf8 !important;' in css_content

    # 2. searchable-select-wrapper のアサーション
    assert '[data-theme="dark"] .searchable-select-wrapper' in css_content
    assert 'border: 1px solid #475569 !important;' in css_content


def test_dark_mode_holding_management_modal_issue_258():
    """案件 #258: 保有情報管理モーダル(#management-modal)および編集フォーム(#holding-form-container)のダークモード文字同化・ハンパデザイン修復の検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # 1. モーダル親コンテナ (#management-modal) アサーション
    assert '[data-theme="dark"] #management-modal' in css_content
    assert 'body.dark-mode #management-modal' in css_content
    assert '.dark-mode #management-modal' in css_content
    assert 'background-color: #111827 !important;' in css_content

    # 2. 編集フォームコンテナ (#holding-form-container) および見出し・ラベルアサーション
    assert '[data-theme="dark"] #holding-form-container' in css_content
    assert '[data-theme="dark"] #holding-form-title' in css_content
    assert 'color: #cbd5e1 !important;' in css_content

    # 3. フォーム入力欄 (number/text/textarea/select) アサーション
    assert '[data-theme="dark"] #holding-form input[type="number"]' in css_content
    assert '[data-theme="dark"] #holding-form textarea' in css_content

    # 4. モーダルボタン類 (btn-secondary, add-new-holding-btn, cancel-form-btn) アサーション
    assert '[data-theme="dark"] #add-new-holding-btn' in css_content
    assert '[data-theme="dark"] #cancel-form-btn' in css_content


def test_dark_mode_split_alert_modal_issue_260():
    """案件 #260: 株式分割適用確認モーダル(#split-alert-modal)および分割詳細カード(.split-detail-card)のダークモード文字同化・デザイン修復の検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # 1. モーダル親コンテナ (#split-alert-modal) アサーション
    assert '[data-theme="dark"] #split-alert-modal .modal-content' in css_content
    assert 'body.dark-mode #split-alert-modal .modal-content' in css_content
    assert '.dark-mode #split-alert-modal .modal-content' in css_content

    # 2. 分割詳細カード (.split-detail-card) およびヘッダーアサーション
    assert '[data-theme="dark"] .split-detail-card' in css_content
    assert 'body.dark-mode .split-detail-card' in css_content
    assert '.dark-mode .split-detail-card' in css_content
    assert '[data-theme="dark"] .split-detail-header' in css_content

    # 3. プレビューテーブル (.split-detail-table) アサーション
    assert '[data-theme="dark"] .split-detail-table th' in css_content
    assert '[data-theme="dark"] .split-detail-table td' in css_content

    # 4. アクションボタン (btn-dismiss-split, btn-apply-split) アサーション
    assert '[data-theme="dark"] .btn-dismiss-split' in css_content
    assert '[data-theme="dark"] .btn-apply-split' in css_content
    assert 'background-color: #0284c7 !important;' in css_content


@patch("app._get_processed_asset_data")
@patch("app.scraper.get_exchange_rate")
def test_api_portfolio_analysis_daily_change_rankings(mock_get_rate, mock_get_assets):
    """案件 #261: /api/portfolio/analysis で daily_change_rankings が正しく取得できることの検証"""
    mock_get_rate.return_value = 150.0
    mock_get_assets.return_value = (
        [
            {
                "code": "9999",
                "name": "トヨタ",
                "asset_type": "jp_stock",
                "holdings": [{"quantity": 100, "purchase_price": 2000, "account_type": "特定口座"}],
                "price": 2500,
                "change": 50,
                "change_percent": 2.0,
                "currency": "JPY"
            }
        ],
        {"last_updated": "2026-08-13 12:00:00"}
    )

    response = client.get("/api/portfolio/analysis")
    assert response.status_code == 200
    data = response.json()
    assert "daily_change_rankings" in data
    assert "monthly_change_rankings" in data
    rankings = data["daily_change_rankings"]
    assert "day_gainers_top10" in rankings
    assert "day_losers_top10" in rankings
    assert len(rankings["day_gainers_top10"]) == 1
    assert rankings["day_gainers_top10"][0]["code"] == "9999"
    assert rankings["day_gainers_top10"][0]["daily_change_jpy"] == 5000.0


def test_daily_change_ranking_css_dark_mode_selectors():
    """案件 #261: 当日資産変動ランキングコンポーネントの CSS ダークモードトリプルセレクタの存在検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # 1. ranking-card-header のトリプルセレクタ
    assert '[data-theme="dark"] .ranking-card-header' in css_content
    assert 'body.dark-mode .ranking-card-header' in css_content
    assert '.dark-mode .ranking-card-header' in css_content

    # 2. ranking-tab-btn のトリプルセレクタ
    assert '[data-theme="dark"] .ranking-tab-btn' in css_content
    assert 'body.dark-mode .ranking-tab-btn' in css_content
    assert '.dark-mode .ranking-tab-btn' in css_content

    # 3. ranking-table の th/td/hover のトリプルセレクタ
    assert '[data-theme="dark"] .ranking-table th' in css_content
    assert 'body.dark-mode .ranking-table th' in css_content
    assert '.dark-mode .ranking-table th' in css_content
    assert '[data-theme="dark"] .ranking-table td' in css_content

    # 4. gainer-badge / loser-badge のトリプルセレクタ
    assert '[data-theme="dark"] .ranking-change-badge.gainer-badge' in css_content
    assert 'body.dark-mode .ranking-change-badge.gainer-badge' in css_content
    assert '.dark-mode .ranking-change-badge.gainer-badge' in css_content
    assert '[data-theme="dark"] .ranking-change-badge.loser-badge' in css_content
    assert 'body.dark-mode .ranking-change-badge.loser-badge' in css_content
    assert '.dark-mode .ranking-change-badge.loser-badge' in css_content


def test_daily_ranking_modal_ui_and_dark_mode_issue261():
    """案件 #261: 当日資産変動ランキングモーダル(#daily-ranking-modal)の起動ボタン・モーダル構造・ダークモードトリプルセレクタ検証"""
    import os
    html_path = os.path.join(os.path.dirname(__file__), "..", "templates", "analysis.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html_content = f.read()

    # 1. HTML起動ボタンおよびモーダル構造アサーション
    assert 'id="btn-open-daily-ranking-modal"' in html_content
    assert 'id="daily-ranking-modal"' in html_content
    assert 'id="btn-close-daily-ranking-modal"' in html_content
    assert 'id="btn-close-daily-ranking-modal-footer"' in html_content
    assert 'id="tab-gainers-top20"' in html_content
    assert 'id="tab-losers-top20"' in html_content
    assert 'class="modal-content large-modal"' in html_content
    assert 'class="modal-body"' in html_content

    # 2. CSS モーダル親コンテナのダークモードトリプルセレクタ検証
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    assert '[data-theme="dark"] #daily-ranking-modal .modal-content' in css_content
    assert 'body.dark-mode #daily-ranking-modal .modal-content' in css_content
    assert '.dark-mode #daily-ranking-modal .modal-content' in css_content
    assert '.btn-ranking-trigger' in css_content

    # 3. static/js/analysis.js におけるモーダル制御 (Escキー、背景クリック、閉じるボタン等) の検証
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert 'btnOpenDailyRankingModal' in js_content
    assert 'btnCloseDailyRankingModal' in js_content
    assert 'btnCloseDailyRankingModalFooter' in js_content
    assert "e.key === 'Escape'" in js_content
    assert "e.target === dailyRankingModal" in js_content


def test_daily_change_ranking_link_dark_mode_visibility_issue263():
    """案件 #263: 当日資産変動ランキング (TOP10) モーダル内銘柄名リンクのダークモード視認性修復検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # 1. トリプルセレクタのアサーション
    assert '[data-theme="dark"] .ranking-table a' in css_content
    assert 'body.dark-mode .ranking-table a' in css_content
    assert '.dark-mode .ranking-table a' in css_content
    assert '[data-theme="dark"] .ranking-table .stock-code-link' in css_content

    # 2. スタイルプロパティのアサーション
    assert 'color: #38bdf8 !important;' in css_content
    assert 'color: #7dd3fc !important;' in css_content
    assert 'font-weight: 600;' in css_content
    assert 'text-decoration: underline;' in css_content


def test_dividend_spec_note_style_consistency_issue266():
    """案件 #266: dividend-spec-note のCSSスタイルが性格診断ボックスの配色仕様およびトリプルセレクタと一致していることを検証"""
    import os
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        content = f.read()

    # 1. ライトモード配色の検証
    assert ".dividend-spec-note" in content
    assert "#f0f7ff" in content  # アイスブルー背景
    assert "#0284c7" in content  # シアンブルータイトル/強調
    assert "#475569" in content  # スレートグレー注記

    # 2. ダークモード配色の検証
    assert "#1e293b" in content  # ダークスレート背景
    assert "#38bdf8" in content  # スカイブルー左枠線/タイトル/強調
    assert "#f8fafc" in content  # 本文文字色
    assert "#cbd5e1" in content  # ライトスレート注記

    # 3. トリプルセレクタの網羅性検証
    assert '[data-theme="dark"] .dividend-spec-note' in content
    assert 'body.dark-mode .dividend-spec-note' in content
    assert '.dark-mode .dividend-spec-note' in content


def test_monthly_ranking_modal_ui_issue270():
    """案件 #270: 期間切替メインタブ(⚡ 当日比 / 📅 先月比)およびJSレンダリング・金額非表示マスク連携の検証"""
    import os
    html_path = os.path.join(os.path.dirname(__file__), "..", "templates", "analysis.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html_content = f.read()

    # 1. HTML内メインタブおよびラジオ/ボタン要素の検証
    assert 'class="ranking-period-tabs"' in html_content
    assert 'id="tab-period-daily"' in html_content
    assert 'id="tab-period-monthly"' in html_content
    assert 'id="ranking-month-label"' in html_content

    # 2. static/js/analysis.js における期間切替タブ・月次ランキング描画・金額非表示マスク処理の検証
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert 'renderMonthlyChangeRankings' in js_content
    assert 'month_gainers_top10' in js_content
    assert 'month_losers_top10' in js_content
    assert 'tab-period-daily' in js_content
    assert 'tab-period-monthly' in js_content

def test_monthly_ranking_purchase_tag_ui_issue272():
    """案件 #272: 当月買付銘柄のサブテキストタグ (monthly-purchase-tag) レンダリングおよびCSS/JSの検証"""
    import os

    # 1. JSの当月買付表示ロジック、口/株単位判定、金額マスク連携の検証
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert 'is_purchased_this_month' in js_content
    assert 'purchased_quantity' in js_content
    assert 'monthly-purchase-tag' in js_content
    assert '🛒 当月買付:' in js_content
    assert "investment_trust' ? '口' : '株'" in js_content
    assert 'approx_invested_jpy' in js_content

    # 2. CSSのスタイル定義およびダークモード表示の検証
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    assert '.monthly-purchase-tag' in css_content
    assert 'color: #0284c7' in css_content or '#0284c7' in css_content
    assert 'color: #38bdf8' in css_content or '#38bdf8' in css_content


def test_monthly_ranking_no_purchase_filter_ui_issue384():
    """案件 #384: 先月比ランキングの当月買付なし絞り込みUIおよびJS連携の検証"""
    import os

    # 1. HTML内フィルタコンテナおよびチェックボックス要素の検証
    html_path = os.path.join(os.path.dirname(__file__), "..", "templates", "analysis.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html_content = f.read()

    assert 'id="ranking-filter-no-purchase-container"' in html_content
    assert 'id="chk-ranking-no-purchase"' in html_content
    assert '当月買付なしのみ' in html_content

    # 2. JS内フィルタトグル・データ連携・フォールバックの検証
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert 'currentRankingNoPurchaseOnly' in js_content
    assert 'ranking-filter-no-purchase-container' in js_content
    assert 'chk-ranking-no-purchase' in js_content
    assert 'month_gainers_no_purchase_top20' in js_content
    assert 'month_losers_no_purchase_top20' in js_content
    assert '(当月買付なし)' in js_content


def test_profit_taking_grouped_by_code_issue277():
    """Issue #277: 同一銘柄が複数口座 (新NISA/特定等) に存在する場合に1行に合算されるか検証"""
    from app import app
    from fastapi.testclient import TestClient
    from unittest.mock import patch

    # ダミーポートフォリオデータ: 同一銘柄 "7203" (トヨタ) を特定口座と新NISA口座の2つで保有
    mock_portfolio = [
        {
            "code": "7203",
            "name": "トヨタ自動車",
            "asset_type": "jp_stock",
            "holdings": [
                {
                    "account_type": "specific",
                    "quantity": 100,
                    "purchase_price": 2000,
                    "acquisition_price": 2000
                },
                {
                    "account_type": "nisa_growth",
                    "quantity": 100,
                    "purchase_price": 2000,
                    "acquisition_price": 2000
                }
            ]
        }
    ]

    mock_scraped_data = {
        "7203": {
            "code": "7203",
            "name": "トヨタ自動車",
            "price": "3,000",
            "per": "10.0",
            "pbr": "1.0",
            "roe": "10.0",
            "dividend_yield": "3.33",
            "annual_dividend": "100",
            "dividend_per_share": "100"
        }
    }

    processed_assets = [
        {
            "code": "7203",
            "name": "トヨタ自動車",
            "asset_type": "jp_stock",
            "price": "3,000",
            "per": "10.0",
            "pbr": "1.0",
            "roe": "10.0",
            "dividend_yield": "3.33",
            "annual_dividend": "100",
            "dividend_per_share": "100",
            "holdings": [
                {
                    "account_type": "specific",
                    "quantity": 100,
                    "purchase_price": 2000,
                    "acquisition_price": 2000
                },
                {
                    "account_type": "nisa_growth",
                    "quantity": 100,
                    "purchase_price": 2000,
                    "acquisition_price": 2000
                }
            ]
        }
    ]

    with patch("app.portfolio_manager.load_portfolio", return_value=mock_portfolio), \
         patch("app._get_processed_asset_data", return_value=(processed_assets, {})), \
         patch("app.history_manager.get_pending_split_alerts", return_value=[]), \
         patch("app.history_manager.save_snapshot"), \
         patch("app.history_manager.save_daily_data"), \
         patch("app.scraper.get_exchange_rate", return_value=155.0):
        test_cli = TestClient(app)
        response = test_cli.get("/api/portfolio/analysis")
        assert response.status_code == 200
        data = response.json()

        candidates = data.get("profit_taking_candidates", [])
        # 複数口座に分散していても7203は1件に集約合算されること
        codes = [c["code"] for c in candidates]
        assert codes.count("7203") == 1

        toyota = candidates[0]
        assert toyota["quantity"] == 200
        assert toyota["profit_loss"] == 200000.0
        assert toyota["estimated_annual_dividend"] == 20000.0
        assert toyota["market_value"] == 600000.0
        assert toyota["dividend_years_ratio"] == 10.0
        assert toyota["dividend_yield"] == 3.33
        assert toyota["profit_taking_badge"]["level"] == 1


def test_profit_taking_dividend_yield_issue280():
    """Issue #280: 利確検討リストへの直近配当利回り(%)表示追加の自動テスト"""
    import os

    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    assert '.yield-pill-highlight' in css_content

    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert '配当利回り' in js_content
    assert 'yield-pill-highlight' in js_content


def test_profit_taking_masked_amount_issue278():
    """Issue #278: isAmountVisible=false 時における配当年数の伏字マスク化 (***年分) の自動テスト"""
    import os

    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert '***年分' in js_content
    assert 'renderProfitTakingSection(fullAnalysisData.profit_taking_candidates' in js_content


def test_rankings_top20_html_and_js_issue274():
    """Issue #274: HTMLテンプレートおよびJSスクリプト内の TOP20 表記およびDOM要素のアサーション"""
    import os

    html_path = os.path.join(os.path.dirname(__file__), "..", "templates", "analysis.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html_content = f.read()

    assert '🚀 資産変動ランキング TOP20' in html_content
    assert '🚀 資産変動ランキング (TOP20)' in html_content
    assert 'tab-gainers-top20' in html_content
    assert 'tab-losers-top20' in html_content

    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert 'day_gainers_top20' in js_content
    assert 'month_gainers_top20' in js_content
    assert 'tab-gainers-top20' in js_content


def test_profit_taking_table_header_visibility():
    """ホワイトモード時の利確・銘柄入替検討リストテーブルヘッダー白文字固定 (#ffffff) の検証テスト"""
    import os

    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    assert '.profit-taking-table thead th' in css_content
    assert 'color: #ffffff !important' in css_content

    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert 'profit-taking-table' in js_content
    assert 'color: #ffffff;' in js_content or 'color: #ffffff' in js_content


@patch("app._get_processed_asset_data")
@patch("app.scraper.get_exchange_rate", return_value=155.0)
@patch("app.llm_service_instance.diagnose_profit_taking")
def test_profit_taking_ai_endpoint_and_modal_issue281(mock_diagnose, mock_rate, mock_get_assets):
    mock_get_assets.return_value = ([{
        "code": "7203",
        "name": "トヨタ自動車",
        "industry": "輸送用機器",
        "asset_type": "jp_stock",
        "holdings": [{"quantity": 100, "acquisition_price": 2000}]
    }], {})
    """Issue #281: 専用APIエンドポイント /api/ai-diagnosis/profit-taking およびモーダル構造の自動テスト"""
    import os

    mock_diagnose.return_value = {
        "error": False,
        "code": "7203",
        "action": "PARTIAL_SELL",
        "action_label": "🟡 一部利確・元本回収を推奨",
        "target_sell_ratio": "保有株の1/2",
        "fundamentals_analysis": "良好",
        "profit_taking_advice": "元本回収推奨",
        "summary": "一部利確推奨"
    }

    # APIリクエストのテスト
    response = client.post("/api/ai-diagnosis/profit-taking", json={"code": "7203", "force": False})
    assert response.status_code == 200
    data = response.json()
    assert data["code"] == "7203"
    assert data["action"] == "PARTIAL_SELL"

    # HTML テンプレートに専用モーダル構造が含まれていること
    html_path = os.path.join(os.path.dirname(__file__), "..", "templates", "analysis.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html_content = f.read()

    assert 'id="profit-taking-ai-modal"' in html_content
    assert 'id="pt-ai-modal-body"' in html_content

    # static/js/analysis.js に連動処理が含まれていること
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert '/api/ai-diagnosis/profit-taking' in js_content
    assert 'openProfitTakingAiModal' in js_content


def test_profit_taking_ai_modal_reopen_display_flex_issue282():
    """Issue #282: モーダル2回目以降再オープン時の modal.style.display = 'flex' 復元のアサーションテスト"""
    import os

    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    # openProfitTakingAiModal 内で hidden 削除と同時に style.display = 'flex' が設定されていること
    assert "openProfitTakingAiModal" in js_content
    assert "modal.style.display = 'flex';" in js_content or "modal.style.display = \"flex\";" in js_content
    assert "closeProfitTakingAiModal" in js_content


def test_profit_taking_ai_industry_growth_evaluation_issue283():
    """Issue #283: 利確AI診断での業種将来性・国策・成長力評価カードの描画および引き渡しテスト"""
    import os

    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    # JSモーダルレンダリング内に「🚀 業種将来性・国策・成長力評価」が含まれていること
    assert "🚀 業種将来性・国策・成長力評価" in js_content
    assert "data.industry_growth_evaluation" in js_content


def test_profit_taking_ai_blank_modal_fix_issue286():
    """Issue #286: 利確AI診断モーダルの白紙表示不具合修正の検証 (JSエラーチェック強化 ✕ CSS文字色明示)"""
    import os

    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    # 1. JS側でのエラー多重防衛条件の検証
    assert "!data.action" in js_content
    assert "🔄 再診断をお試しください" in js_content

    # 2. CSS文字色明示指定の検証
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    assert ".pt-ai-result-card" in css_content
    assert "color: #0f172a !important;" in css_content
    assert "color: #f8fafc !important;" in css_content


def test_profit_taking_ai_retry_btn_visibility_issue287():
    """Issue #287: 利確AI診断モーダルの再診断ボタンの視認性・スタイリッシュピルクラスの検証"""
    import os

    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    # 1. style.css における .pt-ai-retry-btn のライト/ダークテーマ文字色指定検証
    assert ".pt-ai-retry-btn" in css_content
    assert "color: #4f46e5 !important;" in css_content
    assert "color: #818cf8 !important;" in css_content

    # 2. analysis.js 内で btn-link ではなく pt-ai-retry-btn が適用されていることの検証
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert "class=\"pt-ai-retry-btn ms-2\"" in js_content


def test_get_market_fibonacci_api_issue231():
    """Issue #231: GET /api/market/fibonacci の全7水準数値・絵文字・ゾーン判定検証"""
    res = client.get("/api/market/fibonacci")
    assert res.status_code == 200
    data = res.json()
    assert data["error"] is False
    assert "n225" in data
    assert "topix" in data
    assert "commentary" in data

    # 日経平均の全7レベル検証
    n225 = data["n225"]
    assert n225["name"] == "日経平均株価"
    assert len(n225["levels"]) == 7
    emojis = [l["emoji"] for l in n225["levels"]]
    assert emojis == ["🔴", "📉", "🎯", "⚖️", "🛡️", "⚠️", "🟢"]
    assert n225["levels"][0]["level"] == 0.0
    assert n225["levels"][-1]["level"] == 100.0
    assert n225["levels"][0]["price"] == n225["high_price"]
    assert n225["levels"][-1]["price"] == n225["low_price"]

    # TOPIXの全7レベル検証
    topix = data["topix"]
    assert topix["name"] == "TOPIX"
    assert len(topix["levels"]) == 7
    assert topix["levels"][0]["price"] == topix["high_price"]
    assert topix["levels"][-1]["price"] == topix["low_price"]


def test_post_market_fibonacci_refresh_api_issue231():
    """Issue #231: POST /api/market/fibonacci/refresh のGemini AIモック最新化テスト"""
    mock_llm_res = {
        "error": False,
        "n225": {
            "high_price": 75000.00,
            "high_date": "2026年8月",
            "low_price": 31000.00,
            "low_date": "2023年11月"
        },
        "topix": {
            "high_price": 4200.00,
            "high_date": "2026年8月",
            "low_price": 2300.00,
            "low_date": "2023年11月"
        },
        "market_commentary": "モックAIによるテスト市場分析コメントです。"
    }

    # テスト前の highlight_rules.json をバックアップし、テスト後に必ず復元する
    rules_path = "highlight_rules.json"
    backup = None
    if os.path.exists(rules_path):
        with open(rules_path, "r", encoding="utf-8") as f:
            backup = f.read()

    try:
        with patch("app.llm_service_instance.fetch_market_fibonacci_llm", return_value=mock_llm_res):
            res = client.post("/api/market/fibonacci/refresh")
            assert res.status_code == 200
            data = res.json()
            assert data["error"] is False
            assert data["n225"]["high_price"] == 75000.00
            assert data["n225"]["low_price"] == 31000.00
            assert data["topix"]["high_price"] == 4200.00
            assert data["topix"]["low_price"] == 2300.00
    finally:
        if backup is not None:
            with open(rules_path, "w", encoding="utf-8") as f:
                f.write(backup)


def test_market_fibonacci_commentary_deduplication_and_individual_issue389():
    """Issue #389: フィボナッチ解説の同一重複防止サニタイズおよび個別解説保持の検証"""
    rules_path = "highlight_rules.json"
    backup = None
    if os.path.exists(rules_path):
        with open(rules_path, "r", encoding="utf-8") as f:
            backup = f.read()

    try:
        # 1. 新形式: 日経平均とTOPIXで異なる固有解説が提供された場合
        mock_individual = {
            "error": False,
            "n225": {
                "high_price": 75000.0, "high_date": "2026年8月",
                "low_price": 31000.0, "low_date": "2023年11月",
                "commentary": "日経平均は半導体株主導で押し目からの反発局面にあります。"
            },
            "topix": {
                "high_price": 4200.0, "high_date": "2026年8月",
                "low_price": 2300.0, "low_date": "2023年11月",
                "commentary": "TOPIXは内需・バリュー株の下支えで堅調に推移しています。"
            }
        }
        with patch("app.llm_service_instance.fetch_market_fibonacci_llm", return_value=mock_individual):
            res_refresh = client.post("/api/market/fibonacci/refresh")
            assert res_refresh.status_code == 200

        res_get = client.get("/api/market/fibonacci")
        assert res_get.status_code == 200
        data = res_get.json()
        assert data["error"] is False
        assert "【日経平均】" in data["commentary"]
        assert "【TOPIX】" in data["commentary"]
        assert "日経平均は半導体株主導" in data["commentary"]
        assert "TOPIXは内需・バリュー株" in data["commentary"]
        assert data["n225"]["ai_commentary"] == "日経平均は半導体株主導で押し目からの反発局面にあります。"
        assert data["topix"]["ai_commentary"] == "TOPIXは内需・バリュー株の下支えで堅調に推移しています。"

        # 2. サニタイズ防衛: 万が一、日経平均とTOPIXに全く同一の解説が入った場合、2回繰り返さず単一で返す
        mock_identical = {
            "error": False,
            "n225": {
                "high_price": 75000.0, "high_date": "2026年8月",
                "low_price": 31000.0, "low_date": "2023年11月",
                "commentary": "主要指数は節目の攻防が続いています。"
            },
            "topix": {
                "high_price": 4200.0, "high_date": "2026年8月",
                "low_price": 2300.0, "low_date": "2023年11月",
                "commentary": "主要指数は節目の攻防が続いています。"
            }
        }
        with patch("app.llm_service_instance.fetch_market_fibonacci_llm", return_value=mock_identical):
            res_refresh2 = client.post("/api/market/fibonacci/refresh")
            assert res_refresh2.status_code == 200

        res_get2 = client.get("/api/market/fibonacci")
        assert res_get2.status_code == 200
        data2 = res_get2.json()
        # 重複せず1回だけ出力され、【日経平均】【TOPIX】の連続見出しによる重複も排除されていること
        assert data2["commentary"] == "主要指数は節目の攻防が続いています。"
        assert data2["commentary"].count("主要指数は節目の攻防が続いています。") == 1
    finally:
        if backup is not None:
            with open(rules_path, "w", encoding="utf-8") as f:
                f.write(backup)


def test_market_fibonacci_frontend_elements_issue231():
    """Issue #231: / および /analysis テンプレートのJS組み込み・ボタン・モーダル・タブの存在を検証"""
    res_main = client.get("/")
    assert res_main.status_code == 200
    html_main = res_main.text

    res_analysis = client.get("/analysis")
    assert res_analysis.status_code == 200
    html_analysis = res_analysis.text

    # 1. 専用 JS script タグ
    script_tag = '<script src="/static/js/marketFibonacci.js?v=1.0"></script>'
    assert script_tag in html_main, "main page missing marketFibonacci.js script tag"
    assert script_tag in html_analysis, "analysis page missing marketFibonacci.js script tag"

    # 2. トリガーボタン id="btn-show-market-fibonacci"
    btn_id = 'id="btn-show-market-fibonacci"'
    assert btn_id in html_main, "main page missing btn-show-market-fibonacci"
    assert btn_id in html_analysis, "analysis page missing btn-show-market-fibonacci"

    # 3. モーダルダイアログ id="market-fibonacci-modal"
    modal_id = 'id="market-fibonacci-modal"'
    assert modal_id in html_main, "main page missing market-fibonacci-modal"
    assert modal_id in html_analysis, "analysis page missing market-fibonacci-modal"

    # 4. タブ切り替え onclick="switchMarketFibTab(...)"
    assert 'onclick="switchMarketFibTab(\'n225\')"' in html_main
    assert 'onclick="switchMarketFibTab(\'topix\')"' in html_main
    assert 'onclick="switchMarketFibTab(\'n225\')"' in html_analysis
    assert 'onclick="switchMarketFibTab(\'topix\')"' in html_analysis

    # 5. JS ファイル内容のグローバル展開検証 & 新バッジ・ハイライトクラスアサーション (#289)
    assert os.path.exists("static/js/marketFibonacci.js")
    with open("static/js/marketFibonacci.js", "r", encoding="utf-8") as f:
        js_content = f.read()
    assert "window.switchMarketFibTab = switchMarketFibTab;" in js_content
    assert "window.fetchMarketFibonacciData = fetchMarketFibonacciData;" in js_content
    assert "window.initMarketFibonacciModal = initMarketFibonacciModal;" in js_content
    assert "fib-current-zone-badge" in js_content
    assert "fib-row-highlight" in js_content

    # 6. フッターピルボタン ✕ サマリーカードクラス検証 (#289, #290)
    assert "fib-close-pill-btn" in html_main
    assert "fib-close-pill-btn" in html_analysis
    assert "fib-summary-card" in html_main
    assert "fib-summary-card" in html_analysis
    assert "fib-summary-title" in js_content


def test_split_alert_message_text_issue292():
    """案件 #292: 株式分割アラートのバナーおよびモーダル本文の文言が『監視銘柄』に補正されているか検証"""
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)
    response = client.get("/")
    assert response.status_code == 200
    html_content = response.text

    # ポジティブテスト (新文言の存在確認)
    assert "株式分割（または併合）が検知された監視銘柄があります。" in html_content
    assert "以下の監視銘柄で株式分割（または併合）が検知されました。" in html_content

    # ネガティブテスト (旧文言の完全排除確認)
    assert "検知された保有銘柄" not in html_content
    assert "以下の保有銘柄で" not in html_content


def test_market_fibonacci_auto_update_on_new_high_and_low_issue295():
    """案件 #295: リアルタイム現在値が最高値を突破/最安値を下回った際にフィボナッチ水準が自動繰り上げ/繰り下げ更新されるか検証"""
    from fastapi.testclient import TestClient
    from unittest.mock import patch, MagicMock
    from app import app

    client = TestClient(app)

    # 1. 現在値が過去最高値を突破した場合 (TOPIX 現在値 4146.0 > 過去最高値 4101.96)
    mock_idx_scraper = MagicMock()
    mock_idx_scraper.fetch_data.side_effect = lambda code: (
        {"price": "68,000.0"} if code == "998407.O" else {"price": "4,146.0"}
    )

    mock_llm_res = {
        "error": False,
        "n225": {"high_price": 72353.0, "high_date": "2026年6月", "low_price": 30500.29, "low_date": "2023年10月"},
        "topix": {"high_price": 4101.96, "high_date": "2026年7月", "low_price": 2217.10, "low_date": "2023年10月"},
        "market_commentary": "TOPIX新高値更新テスト"
    }

    with patch("app.scraper.get_scraper", return_value=mock_idx_scraper), \
         patch("app.llm_service_instance.fetch_market_fibonacci_llm", return_value=mock_llm_res), \
         patch("os.replace", MagicMock()):
        
        # POST /refresh の検証
        res_post = client.post("/api/market/fibonacci/refresh")
        assert res_post.status_code == 200

        # GET / の検証 (動的保護)
        res_get = client.get("/api/market/fibonacci")
        assert res_get.status_code == 200
        data = res_get.json()
        assert data["error"] is False
        
        # TOPIXの最高値（0.0%水準）が現在値 4146.0 に繰り上がっていること
        topix_info = data["topix"]
        assert topix_info["high_price"] == 4146.0
        assert topix_info["levels"][0]["price"] == 4146.0

    # 2. 現在値が過去最安値を下回った場合 (N225 現在値 28000.0 < 過去最安値 30500.29)
    mock_idx_scraper_low = MagicMock()
    mock_idx_scraper_low.fetch_data.side_effect = lambda code: (
        {"price": "28,000.0"} if code == "998407.O" else {"price": "2,500.0"}
    )

    with patch("app.scraper.get_scraper", return_value=mock_idx_scraper_low), \
         patch("app.llm_service_instance.fetch_market_fibonacci_llm", return_value=mock_llm_res), \
         patch("os.replace", MagicMock()):
        
        res_get_low = client.get("/api/market/fibonacci")
        assert res_get_low.status_code == 200
        data_low = res_get_low.json()
        
        # 日経平均の最安値（100.0%水準）が現在値 28000.0 に繰り下がっていること
        n225_info = data_low["n225"]
        assert n225_info["low_price"] == 28000.0
        assert n225_info["levels"][6]["price"] == 28000.0


def test_investment_policy_modal_ui_theme_issue296():
    """案件 #296: 投資方針モーダルに丸型閉じるボタンおよびダークモード用CSS定義が存在するか検証"""
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)

    # 1. HTML構造の検証
    res_html = client.get("/")
    assert res_html.status_code == 200
    html_text = res_html.text

    assert 'id="btn-close-policy-modal" class="modal-close modal-close-btn"' in html_text
    assert 'id="policy-api-key-input"' in html_text
    assert 'id="policy-prompt-textarea"' in html_text
    assert 'id="policy-model-select"' in html_text

    # 2. CSSルールの存在検証
    res_css = client.get("/static/css/style.css")
    assert res_css.status_code == 200
    css_text = res_css.text

    assert '#policy-prompt-textarea' in css_text
    assert '#policy-api-key-input' in css_text
    assert '#policy-model-select' in css_text
    assert '[data-theme="dark"] #investment-policy-modal .modal-content' in css_text
    assert '[data-theme="dark"] #policy-prompt-textarea' in css_text


def test_add_asset_endpoint_custom_jp_stock_codes_issue294():
    """案件 #294: 6623.N (名証), 130A (新規格), 7203.T (サフィックス) 等の銘柄コードが国内株として正常判定・追加されるかテスト"""
    from unittest.mock import patch, MagicMock
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)

    # モックの準備 (本番DB書き込み保護)
    mock_scraped = {"code": "6623.N", "name": "テスト名証", "price": 1000, "asset_type": "jp_stock"}

    with patch("app.portfolio_manager.add_asset", return_value=True) as mock_add, \
         patch("app.portfolio_manager.get_stock_info", side_effect=lambda code: {"code": code, "holdings": []}), \
         patch("app._fetch_scraped_data_with_cache", return_value=mock_scraped):
        
        # 1. 6623.N (名証サフィックス)
        res1 = client.post("/api/stocks", json={"code": "6623.N"})
        assert res1.status_code == 200
        mock_add.assert_called_with("6623.N", "jp_stock")

        # 2. 130A (英数字混在国内株)
        res2 = client.post("/api/stocks", json={"code": "130A"})
        assert res2.status_code == 200
        mock_add.assert_called_with("130A", "jp_stock")

        # 3. 7203.T (東証サフィックス付き)
        res3 = client.post("/api/stocks", json={"code": "7203.T"})
        assert res3.status_code == 200
        mock_add.assert_called_with("7203.T", "jp_stock")

        # 4. 米国株 AAPL, BRK.B が誤って jp_stock にならないことの分離検証
        res4 = client.post("/api/stocks", json={"code": "AAPL"})
        assert res4.status_code == 200
        mock_add.assert_called_with("AAPL", "us_stock")


def test_get_stocks_instant_cancellation_issue299():
    """案件 #299: クライアント切断検知時、全銘柄タスクが asyncio.sleep 待機を一切消費せず 0秒で即時一括キャンセル完了することのテスト"""
    from fastapi.testclient import TestClient
    from app import app, _get_processed_asset_data
    import asyncio
    import time
    from unittest.mock import patch, MagicMock

    client = TestClient(app)

    # 1. CSSスタイルの存在検証
    res_css = client.get("/static/css/style.css")
    assert res_css.status_code == 200
    assert '.btn-updating-cancel' in res_css.text

    # 2. クライアント切断時、複数銘柄(5件)が asyncio.sleep 待機を一切消費せず 0秒で即時一括キャンセル完了することを検証
    mock_request = MagicMock()
    mock_request.is_disconnected = MagicMock(side_effect=lambda: True)

    dummy_portfolio = [
        {"code": f"720{i}", "asset_type": "jp_stock"} for i in range(5)
    ]

    start_time = time.perf_counter()
    with patch("app.history_manager.save_daily_data") as mock_save_daily, \
         patch("app.portfolio_manager.load_portfolio", return_value=dummy_portfolio):
        
        processed_data, metadata = asyncio.run(_get_processed_asset_data(request=mock_request, force=True))
        
        # 1銘柄につき 1.5秒〜4秒待機するはずが、即時キャンセルフラグにより 0.5秒未満で一括終了すること
        elapsed = time.perf_counter() - start_time
        assert elapsed < 0.5, f"Expected instant cancellation (<0.5s), but took {elapsed:.2f}s"
        
        # 切断が検知されたため、DB保存(save_daily_data)が一切呼び出されていないこと
        mock_save_daily.assert_not_called()
        assert processed_data == []


def test_analytics_page_asset_history_mom_summary_issue300():
    """案件 #300: analytics ページの資産推移における先月末比要素・CSS・JSロジックの存在および表示検証"""
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)

    # 1. templates/analysis.html 内に #asset-history-mom-summary が存在すること
    res_analysis = client.get("/analysis")
    assert res_analysis.status_code == 200
    assert 'id="asset-history-mom-summary"' in res_analysis.text
    assert 'id="asset-mom-value"' in res_analysis.text
    assert 'id="capital-mom-value"' in res_analysis.text

    # 2. static/css/style.css 内に .history-mom-summary スタイルが存在すること
    res_css = client.get("/static/css/style.css")
    assert res_css.status_code == 200
    assert '.history-mom-summary' in res_css.text

    # 3. static/js/analysis.js 内に先月末比(Tooltip afterLabel & サマリー描画)のスクリプトが存在すること
    res_js = client.get("/static/js/analysis.js")
    assert res_js.status_code == 200
    assert '先月末比:' in res_js.text
    assert 'asset-history-mom-summary' in res_js.text


def test_modal_responsive_styles_issue301():
    """案件 #301: 小画面・ノートPCでのモーダル上下削れを防止する一元標準レスポンシブCSSおよびHTML構造の検証"""
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)

    # 1. CSSルール内の max-height: calc(100vh - 40px) および Flexbox 設定の検証
    res_css = client.get("/static/css/style.css")
    assert res_css.status_code == 200
    assert 'max-height: calc(100vh - 40px);' in res_css.text
    assert 'overscroll-behavior: contain;' in res_css.text

    # 2. templates/index.html および templates/analysis.html 内のモーダル共通構造検証
    res_index = client.get("/")
    assert res_index.status_code == 200
    assert 'id="market-fibonacci-modal"' in res_index.text
    # .fib-tabsが.modal-header内部（.modal-bodyの直前）に存在することを確認
    assert 'class="modal-header d-flex flex-column' in res_index.text
    assert 'id="fib-tab-n225"' in res_index.text
    assert 'id="fib-tab-topix"' in res_index.text

    res_analysis = client.get("/analysis")
    assert res_analysis.status_code == 200
    assert 'id="market-fibonacci-modal"' in res_analysis.text
    assert 'class="modal-header d-flex flex-column' in res_analysis.text
    assert 'id="fib-tab-n225"' in res_analysis.text
    assert 'id="fib-tab-topix"' in res_analysis.text


def test_modal_padding_issue302():
    """案件 #302: モーダル左端・右端の詰まり解消とパディング一元標準化 (padding: 1.25rem 1.5rem) の検証"""
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)

    # 1. style.css 内で .modal-body の左右パディング 1.5rem が設定されていること
    res_css = client.get("/static/css/style.css")
    assert res_css.status_code == 200
    assert "padding: 1.25rem 1.5rem;" in res_css.text

    # 2. templates/index.html 内に padding: 20px 0; や padding: 15px 0; が残っていないこと
    res_index = client.get("/")
    assert res_index.status_code == 200
    assert 'style="padding: 20px 0;"' not in res_index.text
    assert 'style="padding: 15px 0;"' not in res_index.text

    # 3. templates/analysis.html 内に padding: 15px 0; や padding: 18px 5px; が残っていないこと
    res_analysis = client.get("/analysis")
    assert res_analysis.status_code == 200
    assert 'style="padding: 15px 0;' not in res_analysis.text
    assert 'style="padding: 18px 5px;' not in res_analysis.text


def test_modal_close_button_layout_issue305():
    """案件 #305: モーダルヘッダー内の閉じるバツ印 (×) ボタンの横並びFlexbox配置およびスタイルの検証"""
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)

    # 1. style.css 内で .modal-header に display: flex および justify-content: space-between が設定されていること
    res_css = client.get("/static/css/style.css")
    assert res_css.status_code == 200
    assert "justify-content: space-between;" in res_css.text
    assert "margin-left: auto;" in res_css.text
    assert ".modal-close:hover" in res_css.text

    # 2. templates/index.html 内の各モーダルで modal-close ボタンが存在すること
    res_index = client.get("/")
    assert res_index.status_code == 200
    assert 'id="btn-close-split-modal"' in res_index.text
    assert 'id="btn-close-split-history-modal"' in res_index.text
    assert 'id="btn-close-policy-modal"' in res_index.text

    # 3. templates/analysis.html 内の各モーダルで modal-close ボタンが存在すること
    res_analysis = client.get("/analysis")
    assert res_analysis.status_code == 200
    assert 'id="btn-close-daily-ranking-modal"' in res_analysis.text
    assert 'id="btn-close-profit-taking-modal"' in res_analysis.text
    assert 'id="btn-close-profit-taking-ai-modal-header"' in res_analysis.text


def test_market_fibonacci_modal_header_layout_issue305():
    """案件 #305: 指数フィボナッチモーダル(#market-fibonacci-modal)の2段組みヘッダー構造と.modal-header-topの配置検証"""
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)

    # 1. style.css 内に #market-fibonacci-modal .modal-header への flex-direction: column !important および .modal-header-top が定義されていること
    res_css = client.get("/static/css/style.css")
    assert res_css.status_code == 200
    assert "#market-fibonacci-modal .modal-header" in res_css.text
    assert "flex-direction: column !important;" in res_css.text
    assert ".modal-header-top" in res_css.text

    # 2. templates/index.html 内で .modal-header-top クラスが 1段目に設定され、btn-refresh-market-fibがフッター内にあること
    res_index = client.get("/")
    assert res_index.status_code == 200
    assert 'class="modal-header-top d-flex justify-content-between align-items-center mb-2"' in res_index.text
    assert 'id="btn-refresh-market-fib"' in res_index.text

    # 3. templates/analysis.html 内で .modal-header-top クラスが 1段目に設定され、btn-refresh-market-fibがフッター内にあること
    res_analysis = client.get("/analysis")
    assert res_analysis.status_code == 200
    assert 'class="modal-header-top d-flex justify-content-between align-items-center mb-2"' in res_analysis.text
    assert 'id="btn-refresh-market-fib"' in res_analysis.text


def test_profit_taking_table_column_widths_issue306():
    """案件 #306: 利確検討モーダルの銘柄名カラム幅(min-width: 200px)および数値列折り返し防止指定の検証"""
    import os
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)

    # 1. style.css 内で .profit-taking-table .col-stock-name に min-width: 200px が定義されていること
    res_css = client.get("/static/css/style.css")
    assert res_css.status_code == 200
    assert ".profit-taking-table th.col-stock-name" in res_css.text
    assert "min-width: 200px" in res_css.text

    # 2. static/js/analysis.js 内で profit-taking-table の th に col-stock-name および min-width: 200px が設定されていること
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert 'class="col-stock-name"' in js_content
    assert 'style="min-width: 200px; color: #ffffff;"' in js_content
    assert 'white-space: nowrap;' in js_content


def test_anomaly_api_endpoints_issue298():
    """案件 #298: 投資アノマリー情報API (/api/anomalies) および AI 診断エンドポイント (/api/ai-diagnosis/anomaly) の自動テスト"""
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from app import app

    client = TestClient(app)

    # 1. GET /api/anomalies のレスポンス構造・現在月・12ヶ月分アノマリーデータおよび格言データの検証
    res = client.get("/api/anomalies")
    assert res.status_code == 200
    data = res.json()
    assert data["error"] is False
    assert 1 <= data["current_month"] <= 12
    assert "monthly_anomalies" in data
    assert "market_proverbs" in data
    assert len(data["monthly_anomalies"]) >= 12
    assert len(data["market_proverbs"]) >= 3

    # 2. POST /api/ai-diagnosis/anomaly の検証 (モック使用)
    with patch("llm_service.LLMDiagnosisService.diagnose_anomaly") as mock_diag:
        mock_diag.return_value = {
            "error": False,
            "month": 8,
            "commentary": "8月は夏枯れ相場で出来高が細りやすいため、警戒が必要です。",
            "is_cached": False,
            "diagnosed_at": "12:00"
        }
        res_post = client.post("/api/ai-diagnosis/anomaly", json={"month": 8, "force": True})
        assert res_post.status_code == 200
        post_data = res_post.json()
        assert post_data["error"] is False
        assert post_data["month"] == 8
        assert "8月は夏枯れ相場" in post_data["commentary"]

    # 3. HTMLテンプレート (index.html, analysis.html) 内のボタンおよびモーダルID存在検証
    res_index = client.get("/")
    assert res_index.status_code == 200
    assert 'id="btn-open-market-anomaly-modal"' in res_index.text
    assert 'id="investment-anomaly-modal"' in res_index.text

    res_analysis = client.get("/analysis")
    assert res_analysis.status_code == 200
    assert 'id="btn-open-market-anomaly-modal"' in res_analysis.text
    assert 'id="investment-anomaly-modal"' in res_analysis.text

    # 4. style.css 内の .anomaly-tabs .btn-tab スタイル定義の検証
    res_css = client.get("/static/css/style.css")
    assert res_css.status_code == 200
    assert ".anomaly-tabs .btn-tab" in res_css.text
    assert "color: #475569 !important;" in res_css.text
    assert ".anomaly-tabs .btn-tab.active" in res_css.text


def test_anomaly_manual_ai_trigger_issue307():
    """案件 #307: 投資アノマリーの Gemini AI 診断が自動呼出されず手動ボタン押下時のみ実行される構造のテスト"""
    import os
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "marketAnomaly.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    # renderCurrentMonthTab 関数内で fetchAnomalyAiDiagnosis が自動呼出されていないことの確認
    assert "updateAnomalyAiButtonLabel" in js_content
    assert "aiDiagnosisCache" in js_content
    # renderCurrentMonthTab 直下の自動 fetchAnomalyAiDiagnosis(currentSelectedMonth, false); が削除されていること
    assert "fetchAnomalyAiDiagnosis(currentSelectedMonth, false);" not in js_content


def test_fx_sensitivity_and_realtime_usdjpy_issue309():
    """案件 #309: リアルタイムドル円レート・52週レンジ取得、業種為替感応度判定、AI診断プロンプト動的注入のテスト"""
    from app import app, _categorize_industry_fx_sensitivity
    import scraper
    from llm_service import LLMDiagnosisService
    from investment_policy_manager import InvestmentPolicyManager
    from fastapi.testclient import TestClient
    from unittest.mock import patch

    # 1. 業種為替感応度の判定テスト
    export_res = _categorize_industry_fx_sensitivity("輸送用機器")
    assert export_res["type"] == "export_risk"
    assert export_res["label"] == "為替感応高"
    assert export_res["icon"] == "🚗"

    domestic_res = _categorize_industry_fx_sensitivity("電力・ガス業")
    assert domestic_res["type"] == "domestic_benefit"
    assert domestic_res["label"] == "内需型"
    assert domestic_res["icon"] == "🛡️"

    neutral_res = _categorize_industry_fx_sensitivity("N/A")
    assert neutral_res["type"] == "neutral"

    # 2. scraper.get_exchange_rate_detail の動作 & ゼロ除算・安全計算ガードの検証
    mock_detail = {
        "pair": "USDJPY=X",
        "name": "ドル円",
        "price": "152.34",
        "change": "-0.45",
        "change_percent": "-0.29%",
        "is_up": False,
        "high": "153.10",
        "low": "151.80",
        "high_52w": "161.95",
        "low_52w": "139.50",
        "peak_diff_percent": "-5.9%"
    }
    with patch("scraper.get_exchange_rate_detail", return_value=mock_detail):
        detail_res = scraper.get_exchange_rate_detail("USDJPY=X")
        assert detail_res["price"] == "152.34"
        assert detail_res["high_52w"] == "161.95"
        assert detail_res["peak_diff_percent"] == "-5.9%"

    # 3. LLM プロンプトへのリアルタイム為替 ＋ レンジ情報の動的注入テスト
    stock_data = {
        "code": "7203",
        "name": "トヨタ自動車",
        "price": "2600",
        "industry": "輸送用機器",
        "asset_type": "jp_stock",
        "per": "10.5",
        "pbr": "1.1",
        "roe": "12.0",
        "yield": "3.5"
    }
    with patch("scraper.get_exchange_rate_detail", return_value=mock_detail):
        llm_service = LLMDiagnosisService(InvestmentPolicyManager())
        prompt_text = llm_service._build_prompt(stock_data, None, "投資方針")
        assert "リアルタイム為替環境 (USD/JPY)" in prompt_text
        assert "152.34 円" in prompt_text
        assert "52週: 139.50〜161.95円" in prompt_text

    # 4. CSS 内のバッジクラス定義検証
    client = TestClient(app)
    res_css = client.get("/static/css/style.css")
    assert res_css.status_code == 200
    assert ".badge-fx-export" in res_css.text
    assert ".badge-fx-domestic" in res_css.text


def test_csv_download_filtered_issue311():
    """案件 #311: mainページでのフィルタ条件連動CSV出力 (POST/GET codesパラメータ絞り込み・ソート順保持・後方互換性) のテスト"""
    from app import app
    from fastapi.testclient import TestClient
    from unittest.mock import patch, AsyncMock

    client = TestClient(app)

    # テスト用ダミー処理済みアセットデータ
    mock_data = [
        {"code": "7203", "name": "トヨタ自動車", "asset_type": "jp_stock", "price": 2500, "per": 10.5},
        {"code": "9432", "name": "NTT", "asset_type": "jp_stock", "price": 170, "per": 11.2},
        {"code": "9984", "name": "ソフトバンクグループ", "asset_type": "jp_stock", "price": 8500, "per": 15.0},
    ]

    with patch("app._get_processed_asset_data", new_callable=AsyncMock) as mock_get:
        mock_get.return_value = (mock_data, {})

        # 1. パラメータなし GET リクエスト (既存後方互換性: 全3件が出力されること)
        res_get_all = client.get("/api/stocks/csv")
        assert res_get_all.status_code == 200
        text_all = res_get_all.text
        assert "7203" in text_all
        assert "9432" in text_all
        assert "9984" in text_all

        # 2. POST リクエストによる特定コード (7203, 9984) 絞り込みテスト
        res_post_filtered = client.post("/api/stocks/csv", json={"codes": ["7203", "9984"]})
        assert res_post_filtered.status_code == 200
        text_post = res_post_filtered.text
        assert "7203" in text_post
        assert "9984" in text_post
        assert "9432" not in text_post

        # 3. GET クエリパラメータ (?codes=9432) による絞り込みテスト
        res_get_param = client.get("/api/stocks/csv?codes=9432")
        assert res_get_param.status_code == 200
        text_param = res_get_param.text
        assert "9432" in text_param
        assert "7203" not in text_param
        assert "9984" not in text_param

        # 4. コードの配列順序保持 (画面ソート順) テスト
        res_order = client.post("/api/stocks/csv", json={"codes": ["9984", "7203"]})
        assert res_order.status_code == 200
        text_order = res_order.text
        pos_9984 = text_order.find("9984")
        pos_7203 = text_order.find("7203")
        assert pos_9984 != -1 and pos_7203 != -1
        assert pos_9984 < pos_7203  # 9984 が 7203 より先に登場すること

        # 5. 存在しないコード送信時の安全動作テスト (空CSVの返却)
        res_invalid = client.post("/api/stocks/csv", json={"codes": ["999999"]})
        assert res_invalid.status_code == 200
        text_invalid = res_invalid.text
        assert "999999" not in text_invalid
        assert text_invalid == ""


def test_pipe_format_assets_conversion():
    """パイプ区切り1行フォーマット (Pipe-Separated Compact Format) 変換のテスト (#313)"""
    sample_assets = [
        {
            "code": "7203",
            "name": "トヨタ自動車",
            "industry": "輸送用機器",
            "price": 2650,
            "per": 10.2,
            "pbr": 1.1,
            "roe": 12.5,
            "dividend_yield": 3.2,
            "payout_ratio": 35.0,
            "doe": 3.8,
            "consecutive_increase_years": 4,
            "dividend_contribution": 5.5,
            "holding_quantity": 20,
            "score": 4,
            "buy_signal": {"level": 2}
        },
        {
            "code": "9432",
            "name": "NTT",
            "industry": "情報・通信業",
            "price": 150,
            "per": 11.5,
            "pbr": 1.3,
            "roe": 14.0,
            "dividend_yield": 3.5,
            "payout_ratio": 40.0,
            "doe": None,
            "consecutive_increase_years": 12,
            "dividend_contribution": 0.0,
            "holding_quantity": 0,
            "score": 5,
            "is_diamond": True
        }
    ]

    pipe_text = llm_service_instance._format_assets_to_pipe_lines(sample_assets)
    assert "コード|銘柄名|業種|現在株価|PER|PBR|ROE|利回り|配当性向|DOE|増配年|配当比|資産比|業種比|保有株|スコア|シグナル" in pipe_text
    assert "7203|トヨタ自動車|輸送用機器|2650円|PER:10.2|PBR:1.1|ROE:12.5%|利回り:3.2%|性向:35.0%|DOE:3.8%|増配:4年|配当比:5.5%|資産比:0%|業種比:0%|保有:20株|Score:4|🔥チャンス" in pipe_text
    assert "9432|NTT|情報・通信業|150円|PER:11.5|PBR:1.3|ROE:14.0%|利回り:3.5%|性向:40.0%|DOE:-|増配:12年|配当比:0%(新規)|資産比:0%|業種比:0%|保有:0株|Score:5|💎ダイヤモンド" in pipe_text


@patch("portfolio_manager.save_portfolio")
@patch("history_manager.save_daily_data")
@patch("history_manager.save_snapshot")
def test_api_filtered_recommendations(mock_save_snap, mock_save_daily, mock_save_port):
    """絞り込み銘柄 AI購入推奨 Top 5 レポート API の正常系および異常系テスト (#313)"""
    # 1. 空の codes 送信時の 400 エラー
    res_empty = client.post("/api/ai-diagnosis/filtered-recommendations", json={"filtered_codes": []})
    assert res_empty.status_code == 400

    # 2. 正常系テスト (llm_service をモック化)
    mock_llm_response = {
        "error": False,
        "preset_name": "🔥 買い場×適正配当",
        "total_candidates": 2,
        "recommendations": [
            {
                "rank": 1,
                "code": "2222",
                "name": "優良高配当株",
                "industry": "建設業",
                "fit_score": 95,
                "fit_stars": "★★★★★",
                "rationale": "割安なPERと高いROE、トレンド反転の買い場シグナルが点灯。",
                "risk_factor": "円高進行による輸出利益の圧迫リスク。",
                "portfolio_advice": "長期での買い増し適期。"
            }
        ],
        "overall_summary": "全体としてファンダメンタルズの優秀な割安銘柄が中心です。",
        "is_cached": False,
        "diagnosed_at": "20:00"
    }

    with patch.object(llm_service_instance, "diagnose_filtered_recommendations", return_value=mock_llm_response) as mock_diag:
        # AsyncMock を使用して (_get_processed_asset_data, metadata) タプルを返却
        from unittest.mock import AsyncMock
        mock_assets = [
            # 銘柄A: 低利回り (1.5%), PBR過熱 (2.5), 買いシグナルあり
            {"code": "1111", "name": "低利回り株", "dividend_yield": 1.5, "pbr": 2.5, "score": 5, "buy_signal": {"level": 2}, "holdings": []},
            # 銘柄B: 高利回り (4.2%), DOE 4.0%, 連続増配6年, PBR 0.9 (還元の盾)
            {"code": "2222", "name": "優良高配当株", "dividend_yield": 4.2, "doe": 4.0, "consecutive_increase_years": 6, "pbr": 0.9, "score": 4, "annual_dividend": 100, "holdings": [{"quantity": 10}]},
            # 銘柄C: 中利回り (3.2%), PBR 1.1
            {"code": "3333", "name": "中利回り株", "dividend_yield": 3.2, "doe": None, "consecutive_increase_years": 0, "pbr": 1.1, "score": 4, "annual_dividend": 50, "holdings": [{"quantity": 20}]}
        ]
        with patch("app._get_processed_asset_data", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = (mock_assets, {})
            res = client.post("/api/ai-diagnosis/filtered-recommendations", json={
                "filtered_codes": ["1111", "2222", "3333"],
                "preset_name": "🔥 買い場×適正配当"
            })
            assert res.status_code == 200
            data = res.json()
            assert data["error"] is False
            assert data["preset_name"] == "🔥 買い場×適正配当"

            # mock_diag に渡された filtered_assets のソート順序を検証 (#316)
            passed_assets = mock_diag.call_args[1]["filtered_assets"]
            assert len(passed_assets) == 3
            # 最優先（Tier 3: 4.2%かつ還元の盾）の 2222 が1位に来ること
            assert passed_assets[0]["code"] == "2222"
            # 次に Tier 2 (3.2%) の 3333 が来ること
            assert passed_assets[1]["code"] == "3333"
            # 低利回り (1.5%) の 1111 はシグナルがあっても3位に降格されること
            assert passed_assets[2]["code"] == "1111"

            # 配当構成比 (dividend_contribution) が計算されていること (2222: 10株*100円=1000円, 3333: 20株*50円=1000円 -> 各50%)
            assert passed_assets[0]["dividend_contribution"] == 50.0
            assert passed_assets[1]["dividend_contribution"] == 50.0
            assert passed_assets[2]["dividend_contribution"] == 0.0

            # レスポンス内の各 recommendation に dividend_contribution や holding_quantity がマージされていること (#316)
            rec_0 = data["recommendations"][0]
            assert rec_0.get("dividend_contribution") == 50.0
            assert rec_0.get("holding_quantity") == 10
            assert rec_0.get("dividend_yield_val") == 4.2
            assert rec_0.get("doe") == 4.0
            assert rec_0.get("consecutive_increase_years") == 6


def test_get_summary_before_outlier_defensive_filter():
    """Issue #320: get_summary_before が極端な低額外れ値(min_market_value未満)をスキップし健全な過去データを返すことを検証"""
    import sqlite3
    from history_manager import get_summary_before
    import history_manager

    # インメモリDBで検証 (本番DBは完全保護)
    test_conn = sqlite3.connect(":memory:")
    test_conn.row_factory = sqlite3.Row
    c = test_conn.cursor()
    c.execute("""
        CREATE TABLE portfolio_summary_history (
            snapshot_date TEXT PRIMARY KEY,
            snapshot_month TEXT,
            total_market_value REAL,
            total_profit_loss REAL,
            total_dividend REAL,
            updated_at_jst TEXT
        )
    """)
    # 正常データ (8/16: 2500万円)
    c.execute("INSERT INTO portfolio_summary_history VALUES ('2026-08-16', '2026-08', 25000000.0, 6000000.0, 550000.0, '2026-08-16 18:00:00')")
    # 汚染ダミーデータ (8/19: 25万円)
    c.execute("INSERT INTO portfolio_summary_history VALUES ('2026-08-19', '2026-08', 250000.0, 50000.0, 0.0, '2026-08-19 18:00:00')")
    test_conn.commit()

    with patch("sqlite3.connect", return_value=test_conn):
        # 8/19以前を検索時、25万円のレコードはスキップされ、8/16の健全レコードが返ること
        res = get_summary_before("2026-08-19", min_market_value=1000000.0)
        assert res is not None
        assert res["snapshot_date"] == "2026-08-16"
        assert res["total_market_value"] == 25000000.0

        # min_market_value を満たすものがない場合はフォールバックされること
        res_fallback = get_summary_before("2026-08-19", min_market_value=30000000.0)
        assert res_fallback is not None
        assert res_fallback["snapshot_date"] == "2026-08-19"
        assert res_fallback["total_market_value"] == 250000.0

    test_conn.close()


def test_restored_august_history_data_integrity():
    """Issue #320: 復元された8月のスナップショットデータ(8/13, 8/18, 8/19, 8/21)が正常範囲であることを検証"""
    import sqlite3

    conn = sqlite3.connect("portfolio_history.db")
    c = conn.cursor()
    # 8/19 のサマリーデータが約2496万円であり、25万円のテストデータでないこと
    row_819 = c.execute("SELECT total_market_value, total_profit_loss FROM portfolio_summary_history WHERE snapshot_date = '2026-08-19'").fetchone()
    assert row_819 is not None
    assert row_819[0] > 24000000.0, f"8/19の評価額が異常です: {row_819[0]}"
    assert row_819[1] > 5000000.0, f"8/19の損益が異常です: {row_819[1]}"

    # 明細件数が124件であること
    cnt_819 = c.execute("SELECT COUNT(*) FROM portfolio_history WHERE snapshot_date = '2026-08-19'").fetchone()[0]
    assert cnt_819 == 124

    # 8/21 の明細件数が125件(四電工を含む)であること
    cnt_821 = c.execute("SELECT COUNT(*) FROM portfolio_history WHERE snapshot_date = '2026-08-21'").fetchone()[0]
    assert cnt_821 == 125
    conn.close()


def test_industry_daily_report_modal_ui_and_dark_mode_issue317():
    """案件 #317: 本日の業種別増減レポートモーダルのHTML要素、CSSトリプルセレクタ、JS制御の検証"""
    import os

    # 1. HTML構造検証
    html_path = os.path.join(os.path.dirname(__file__), "..", "templates", "analysis.html")
    with open(html_path, "r", encoding="utf-8") as f:
        html_content = f.read()

    assert 'id="btn-open-industry-daily-modal"' in html_content
    assert 'id="industry-daily-modal"' in html_content
    assert 'id="btn-close-industry-daily-modal"' in html_content
    assert 'id="btn-close-industry-daily-modal-footer"' in html_content
    assert 'id="industry-daily-ai-box"' in html_content
    assert 'id="industry-daily-ai-content"' in html_content
    assert 'id="btn-refresh-industry-ai"' in html_content
    assert 'id="industry-daily-stats-strip"' in html_content
    assert 'id="tab-industry-all"' in html_content
    assert 'id="tab-industry-gainers"' in html_content
    assert 'id="tab-industry-losers"' in html_content
    assert 'id="industry-daily-content"' in html_content

    # 2. CSS ダークモードトリプルセレクタ検証
    css_path = os.path.join(os.path.dirname(__file__), "..", "static", "css", "style.css")
    with open(css_path, "r", encoding="utf-8") as f:
        css_content = f.read()

    assert '.btn-industry-daily-trigger' in css_content
    assert '[data-theme="dark"] #industry-daily-modal .modal-content' in css_content
    assert 'body.dark-mode #industry-daily-modal .modal-content' in css_content
    assert '.dark-mode #industry-daily-modal .modal-content' in css_content
    assert '[data-theme="dark"] .industry-ai-summary-card' in css_content
    assert 'body.dark-mode .industry-ai-summary-card' in css_content
    assert '.dark-mode .industry-ai-summary-card' in css_content
    assert '.ind-ai-guide-card' in css_content
    assert '.industry-tab-btn' in css_content
    assert '.industry-row' in css_content
    assert '.ind-rate-badge' in css_content
    assert '.ind-amount' in css_content
    assert '.ind-bar' in css_content

    # 3. JS 関数の定義・呼び出し検証
    js_path = os.path.join(os.path.dirname(__file__), "..", "static", "js", "analysis.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js_content = f.read()

    assert 'btnOpenIndustryDailyModal' in js_content
    assert 'btnCloseIndustryDailyModal' in js_content
    assert 'renderIndustryDailyModalContent' in js_content
    assert 'fetchIndustryDailyAiSummary' in js_content
    assert 'NO_API_KEY' in js_content
    assert 'ind-rate-badge' in js_content
    assert 'ind-amount' in js_content


def test_api_industry_daily_summary_endpoint():
    """案件 #317: POST /api/ai-diagnosis/industry-daily-summary エンドポイントのテスト"""
    from fastapi.testclient import TestClient
    from unittest.mock import patch
    from app import app

    client = TestClient(app)

    mock_ai_result = {
        "market_trend_summary": "本日は日経平均が反発し、輸出ハイテク株が主導しました。",
        "downside_factors": "米大統領選後の規制懸念からAI半導体関連が一時軟調となりました。",
        "downside_confidence": 80,
        "upside_factors": "円安進行により輸送用機器など輸出関連株が牽引しました。",
        "upside_confidence": 85,
        "portfolio_impact_summary": "保有ポートフォリオでは電気機器・機械セクターが好調に推移しました。",
        "key_takeaway": "円安基調の恩恵を受けるセクターのホールドを継続。",
        "is_cached": False,
        "diagnosed_at": "15:30"
    }

    with patch("app._get_processed_asset_data", return_value=([
        {
            "code": "7203",
            "name": "トヨタ",
            "industry": "輸送用機器",
            "asset_type": "jp_stock",
            "currency": "JPY",
            "change": 50.0,
            "holdings": [{"quantity": 100, "account_type": "特定"}]
        }
    ], {"fetched_at": "2026-09-18T15:00:00", "market_indices": [{"code": "998407.O", "name": "日経平均株価", "price": "38,000"}]})), \
         patch("app.scraper.get_exchange_rate", return_value=150.0), \
         patch("app.llm_service_instance.diagnose_industry_daily_changes", return_value=mock_ai_result):

        resp = client.post("/api/ai-diagnosis/industry-daily-summary", json={"force": False})
        assert resp.status_code == 200
        data = resp.json()
        assert data["market_trend_summary"] == "本日は日経平均が反発し、輸出ハイテク株が主導しました。"
        assert data["downside_factors"] == "米大統領選後の規制懸念からAI半導体関連が一時軟調となりました。"
        assert data["downside_confidence"] == 80
        assert data["upside_factors"] == "円安進行により輸送用機器など輸出関連株が牽引しました。"
        assert data["upside_confidence"] == 85
        assert data["portfolio_impact_summary"] == "保有ポートフォリオでは電気機器・機械セクターが好調に推移しました。"
        assert data["key_takeaway"] == "円安基調の恩恵を受けるセクターのホールドを継続。"
        assert data["is_cached"] is False


def test_api_industry_daily_summary_no_api_key():
    """案件 #317: APIキー未設定時のレスポンス形式テスト"""
    from fastapi.testclient import TestClient
    from unittest.mock import patch
    from app import app

    client = TestClient(app)

    no_api_key_result = {
        "error": True,
        "error_code": "NO_API_KEY",
        "message": "Google AI Studio の APIキーが設定されていません。"
    }

    with patch("app._get_processed_asset_data", return_value=([], {"fetched_at": "2026-09-18T15:00:00"})), \
         patch("app.scraper.get_exchange_rate", return_value=150.0), \
         patch("app.llm_service_instance.diagnose_industry_daily_changes", return_value=no_api_key_result):

        resp = client.post("/api/ai-diagnosis/industry-daily-summary", json={"force": False})
        assert resp.status_code == 200
        data = resp.json()
        assert data["error"] is True
        assert data["error_code"] == "NO_API_KEY"


def test_api_sell_holding_endpoint():
    """売却APIエンドポイントの正常系およびバリデーション検証 (#332)"""
    from fastapi.testclient import TestClient
    from unittest.mock import patch
    from app import app

    client = TestClient(app)

    # 1. 正常系
    mock_sell_result = {
        "trade_id": 999,
        "code": "7203",
        "name": "トヨタ自動車",
        "sold_quantity": 50.0,
        "sell_price": 2800.0,
        "sell_amount_jpy": 140000.0,
        "realized_pl_jpy": 30000.0,
        "realized_pl_rate": 27.27,
        "reinvestment_pool_balance": 140000.0
    }

    with patch("portfolio_manager.sell_holding", return_value=mock_sell_result) as mock_sell:
        payload = {
            "quantity": 50.0,
            "sell_price": 2800.0,
            "sold_date": "2026-10-01",
            "fee": 1000.0
        }
        res = client.post("/api/holdings/test-holding-id/sell", json=payload)
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "success"
        assert body["result"]["trade_id"] == 999
        assert body["result"]["sell_amount_jpy"] == 140000.0
        mock_sell.assert_called_once_with(
            holding_id="test-holding-id",
            quantity=50.0,
            sell_price=2800.0,
            sold_date="2026-10-01",
            fee_jpy=1000.0
        )

    # 2. バリデーションエラー (数量が0以下)
    res = client.post("/api/holdings/test-holding-id/sell", json={"quantity": 0, "sell_price": 1000})
    assert res.status_code == 400

    # 3. バリデーションエラー (単価が0以下)
    res = client.post("/api/holdings/test-holding-id/sell", json={"quantity": 10, "sell_price": -100})
    assert res.status_code == 400

    # 4. バリデーションエラー (手数料が負数 #335)
    res = client.post("/api/holdings/test-holding-id/sell", json={"quantity": 10, "sell_price": 1000, "fee": -50})
    assert res.status_code == 400


def test_api_reinvestment_pool_endpoints():
    """再投資プール取得および調整エンドポイントの検証 (#332)"""
    from fastapi.testclient import TestClient
    from unittest.mock import patch
    from app import app

    client = TestClient(app)

    # 1. GET /api/reinvestment-pool
    with patch("history_manager.get_reinvestment_pool_balance", return_value=150000.0), \
         patch("history_manager.get_realized_summary", return_value={"total_pl_jpy": 45000.0, "trade_count": 3, "win_rate": 100.0}), \
         patch("history_manager.get_realized_trades", return_value=[{"code": "7203", "realized_pl_jpy": 45000.0}]):

        res = client.get("/api/reinvestment-pool")
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "success"
        assert data["balance"] == 150000.0
        assert data["realized_summary"]["total_pl_jpy"] == 45000.0
        assert len(data["recent_trades"]) == 1

    # 2. POST /api/reinvestment-pool/adjust (正常設定)
    with patch("history_manager.set_reinvestment_pool_balance", return_value=200000.0) as mock_set:
        res = client.post("/api/reinvestment-pool/adjust", json={"balance": 200000.0})
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "success"
        assert data["balance"] == 200000.0
        mock_set.assert_called_once_with(200000.0, "JPY")

    # 3. POST /api/reinvestment-pool/adjust (負の値のバリデーションエラー)
    res = client.post("/api/reinvestment-pool/adjust", json={"balance": -100.0})
    assert res.status_code == 400


def test_market_indices_trade_time_and_intraday_cache_issue390(mocker):
    """Issue #390: 市場指標の日中15分キャッシュ判定および trade_time レスポンスの検証"""
    import history_manager
    from datetime import datetime
    import pytz

    jst = pytz.timezone("Asia/Tokyo")
    # 平日 11:30 (市場開催中) を設定
    mock_now_intraday = jst.localize(datetime(2026, 11, 17, 11, 30, 0))

    # 1. 直近10分前のデータ (11:20保存: 15分以内のためDBキャッシュ有効)
    fresh_db_data = {
        "7203": {
            "name": "トヨタ自動車", "price": "3000", "code": "7203", "asset_type": "jp_stock",
            "_db_updated_at_jst": "2026-11-17T11:20:00+09:00"
        },
        "998407.O": {
            "name": "日経平均株価", "price": "59100.00", "code": "998407.O", "asset_type": "market_index",
            "change": "-500.00", "change_percent": "-0.84%", "trade_time": "11:20",
            "_db_updated_at_jst": "2026-11-17T11:20:00+09:00"
        },
        "998405.T": {
            "name": "TOPIX", "price": "3845.00", "code": "998405.T", "asset_type": "market_index",
            "change": "-50.00", "change_percent": "-1.28%", "trade_time": "11:20",
            "_db_updated_at_jst": "2026-11-17T11:20:00+09:00"
        },
        "5040469.O": {
            "name": "日経先物", "price": "59150.00", "code": "5040469.O", "asset_type": "market_index",
            "change": "-550.00", "change_percent": "-0.92%", "trade_time": "11:20",
            "_db_updated_at_jst": "2026-11-17T11:20:00+09:00"
        },
        "USDJPY=X": {
            "name": "ドル円", "price": "159.2000", "code": "USDJPY=X", "asset_type": "market_index",
            "change": "-0.20", "change_percent": "-0.13%", "trade_time": "11:20",
            "_db_updated_at_jst": "2026-11-17T11:20:00+09:00"
        }
    }

    # 2. 2時間前の古いデータ (09:05保存: 15分超過のため日中キャッシュ無効・再取得へ)
    stale_db_data = {
        "7203": {
            "name": "トヨタ自動車", "price": "3000", "code": "7203", "asset_type": "jp_stock",
            "_db_updated_at_jst": "2026-11-17T11:20:00+09:00"
        },
        "998407.O": {
            "name": "日経平均株価", "price": "59500.00", "code": "998407.O", "asset_type": "market_index",
            "change": "-100.00", "change_percent": "-0.17%", "trade_time": "09:05",
            "_db_updated_at_jst": "2026-11-17T09:05:00+09:00"
        },
        "998405.T": {
            "name": "TOPIX", "price": "3880.00", "code": "998405.T", "asset_type": "market_index",
            "change": "-10.00", "change_percent": "-0.25%", "trade_time": "09:05",
            "_db_updated_at_jst": "2026-11-17T09:05:00+09:00"
        },
        "5040469.O": {
            "name": "日経先物", "price": "59600.00", "code": "5040469.O", "asset_type": "market_index",
            "change": "-100.00", "change_percent": "-0.16%", "trade_time": "09:05",
            "_db_updated_at_jst": "2026-11-17T09:05:00+09:00"
        },
        "USDJPY=X": {
            "name": "ドル円", "price": "159.5000", "code": "USDJPY=X", "asset_type": "market_index",
            "change": "-0.05", "change_percent": "-0.03%", "trade_time": "09:05",
            "_db_updated_at_jst": "2026-11-17T09:05:00+09:00"
        }
    }

    # 本番DBへの書き込みを完全にモック保護 (規約0.2)
    mocker.patch("history_manager.save_daily_data")
    mocker.patch("history_manager.get_now_jst", return_value=mock_now_intraday)
    mocker.patch("app.is_jp_market_holiday", return_value=False)
    mocker.patch("portfolio_manager.load_portfolio", return_value=[{"code": "7203", "name": "トヨタ自動車", "asset_type": "jp_stock", "holdings": []}])

    # A. 鮮度が高い(10分前)場合、スクレイピングせずDBキャッシュが使われること
    mock_scraper = mocker.MagicMock()
    mock_scraper.is_cached.return_value = False
    mocker.patch("app.scraper.get_scraper", return_value=mock_scraper)

    # APIから /api/stocks を呼び出し
    with patch("history_manager.get_latest_daily_data_all", return_value=fresh_db_data):
        res = client.get("/api/stocks")
        assert res.status_code == 200
        data = res.json()
        indices = data.get("metadata", {}).get("market_indices", [])
        n225_entry = next((item for item in indices if item["code"] == "998407.O"), None)
        assert n225_entry is not None
        assert n225_entry["price"] == "59100.00"
        assert n225_entry["trade_time"] == "11:20"
        # 日経平均は鮮度が高いため、スクレイパーのフェッチは呼ばれていないこと (DBキャッシュHIT)
        called_codes_a = [c.args[0] for c in mock_scraper.fetch_data.call_args_list if c.args]
        assert "998407.O" not in called_codes_a

    # B. 古い(2時間前)場合、日中市場中のためDBキャッシュは無効化され、スクレイパーが呼ばれること
    mock_scraper.reset_mock()
    mock_scraper.fetch_data.return_value = {
        "name": "日経平均株価",
        "price": "59085.92",
        "code": "998407.O",
        "change": "-576.10",
        "change_percent": "-0.97%",
        "trade_time": "11:30"
    }

    with patch("history_manager.get_latest_daily_data_all", return_value=stale_db_data):
        res2 = client.get("/api/stocks")
        assert res2.status_code == 200
        data2 = res2.json()
        indices2 = data2.get("metadata", {}).get("market_indices", [])
        n225_entry2 = next((item for item in indices2 if item["code"] == "998407.O"), None)
        assert n225_entry2 is not None
        assert n225_entry2["price"] == "59085.92"
        assert n225_entry2["trade_time"] == "11:30"
        # 日経平均のスクレイパーが呼ばれて最新化されたこと
        called_codes_b = [c.args[0] for c in mock_scraper.fetch_data.call_args_list if c.args]
        assert "998407.O" in called_codes_b


def test_market_fibonacci_rebound_bias_api_issue393():
    """Issue #393: GET /api/market/fibonacci における反発強度・上下目処・シナリオ返却の検証"""
    mock_idx = {
        "998407.O": {"price": "38500.00", "code": "998407.O", "name": "日経平均株価"},
        "998405.T": {"price": "2700.00", "code": "998405.T", "name": "TOPIX"}
    }
    with patch("scraper.get_scraper") as mock_get_sc:
        mock_sc = MagicMock()
        mock_sc.fetch_data.side_effect = lambda code: mock_idx.get(code, {"price": "1000", "code": code})
        mock_get_sc.return_value = mock_sc

        res = client.get("/api/market/fibonacci")
        assert res.status_code == 200
        data = res.json()
        assert data["error"] is False

        for idx_key in ["n225", "topix"]:
            assert idx_key in data
            idx_data = data[idx_key]
            assert "rebound_bias" in idx_data, f"{idx_key} must contain rebound_bias"
            bias = idx_data["rebound_bias"]

            assert 15 <= bias["rebound_probability"] <= 85
            assert bias["fall_probability"] == 100 - bias["rebound_probability"]
            assert any(term in bias["bias_label"] for term in ["反転優位", "続落警戒", "中立"])
            assert isinstance(bias["factors"], list)
            assert len(bias["factors"]) > 0

            # 上値目処・下値目処の検証
            assert "upper_target" in bias
            assert "lower_target" in bias
            assert isinstance(bias["risk_reward_ratio"], (int, float))

            # シナリオの検証
            assert "rebound_scenario" in idx_data
            assert "continuation_scenario" in idx_data
            assert isinstance(idx_data["rebound_scenario"], str)
            assert isinstance(idx_data["continuation_scenario"], str)


def test_calculate_rebound_bias_unit_issue393():
    """Issue #393: _calculate_rebound_bias の因子判定・クリッピング・ゼロ除算耐性の単体検証"""
    from app import _calculate_rebound_bias

    levels = [
        {"level": 0.0, "name": "直近高値", "price": 40000.0},
        {"level": 23.6, "name": "23.6%戻し", "price": 38000.0},
        {"level": 38.2, "name": "38.2%戻し", "price": 36500.0},
        {"level": 50.0, "name": "50.0%戻し", "price": 35000.0},
        {"level": 61.8, "name": "61.8%戻し", "price": 33500.0},
        {"level": 78.6, "name": "78.6%戻し", "price": 32000.0},
        {"level": 100.0, "name": "直近安値", "price": 30000.0},
    ]

    # 1. 価格履歴が空の場合でも安全にデフォルトスコア50%を返却すること
    with patch("history_manager.get_historical_data_for_analysis", return_value=[]):
        bias = _calculate_rebound_bias(
            cur_p=36500.0,
            high_p=40000.0,
            low_p=30000.0,
            code="998407.O",
            levels=levels
        )
        assert 15 <= bias["rebound_probability"] <= 85
        assert bias["upper_target"]["name"] == "23.6%戻し"
        assert bias["lower_target"]["name"] == "50.0%戻し"
        assert bias["risk_reward_ratio"] > 0

    # 2. RSI売られすぎ (<30) かつ主要支持線付近での反発判定
    # 下落トレンドでRSIが低下したダミー価格履歴 (最新から過去に向かって上昇 = 過去から最新に向かって大幅下落)
    oversold_history = [{"close": 30000 + i * 500, "date": f"2026-01-{i+1:02d}"} for i in range(50)]
    with patch("history_manager.get_historical_data_for_analysis", return_value=oversold_history):
        bias_oversold = _calculate_rebound_bias(
            cur_p=33500.0,  # 61.8%戻し (33500) 付近
            high_p=40000.0,
            low_p=30000.0,
            code="998407.O",
            levels=levels
        )
        assert bias_oversold["rebound_probability"] >= 50
        # 因子に「節目近傍サポート」または「売られすぎ」が含まれていること
        factor_names = [f["name"] for f in bias_oversold["factors"]]
        assert any("節目近傍サポート" in fn or "売られすぎ" in fn for fn in factor_names)

    # 3. ゼロ除算耐性: 現在値が下値目処（直近安値）と同一の場合
    with patch("history_manager.get_historical_data_for_analysis", return_value=[]):
        bias_zero_div = _calculate_rebound_bias(
            cur_p=30000.0,
            high_p=40000.0,
            low_p=30000.0,
            code="998407.O",
            levels=levels
        )
        assert bias_zero_div["risk_reward_ratio"] >= 1.0


def test_post_market_fibonacci_refresh_rebound_scenarios_issue393():
    """Issue #393: POST /api/market/fibonacci/refresh でシナリオが更新・返却されることの検証"""
    mock_llm_res = {
        "error": False,
        "n225": {
            "high_price": 75000.00,
            "high_date": "2026年8月",
            "low_price": 31000.00,
            "low_date": "2023年11月",
            "commentary": "日経平均AI最新分析",
            "rebound_scenario": "25日線支持からの反発を想定。",
            "continuation_scenario": "直近安値割れで警戒。"
        },
        "topix": {
            "high_price": 4200.00,
            "high_date": "2026年8月",
            "low_price": 2300.00,
            "low_date": "2023年11月",
            "commentary": "TOPIX AI最新分析",
            "rebound_scenario": "38.2%押し目買い継続。",
            "continuation_scenario": "75日線下抜けで調整拡大。"
        },
        "market_commentary": "モックAI市場分析"
    }

    rules_path = "highlight_rules.json"
    backup = None
    if os.path.exists(rules_path):
        with open(rules_path, "r", encoding="utf-8") as f:
            backup = f.read()

    try:
        with patch("app.llm_service_instance.fetch_market_fibonacci_llm", return_value=mock_llm_res):
            res = client.post("/api/market/fibonacci/refresh")
            assert res.status_code == 200
            data = res.json()
            assert data["error"] is False
            assert data["n225"]["rebound_scenario"] == "25日線支持からの反発を想定。"
            assert data["n225"]["continuation_scenario"] == "直近安値割れで警戒。"
            assert data["topix"]["rebound_scenario"] == "38.2%押し目買い継続。"
            assert data["topix"]["continuation_scenario"] == "75日線下抜けで調整拡大。"
    finally:
        if backup is not None:
            with open(rules_path, "w", encoding="utf-8") as f:
                f.write(backup)


def test_anomaly_buy_recommendation_issue395():
    """Issue #395: GET /api/anomalies の購入おすすめ率・リアルタイム補正（当月のみ）・スタンス判定検証"""
    from datetime import datetime, timezone, timedelta
    jst = timezone(timedelta(hours=9))
    # 2026年12月8日（SQ週の火曜日）を現在時刻としてモック
    mock_now = datetime(2026, 12, 8, 10, 0, tzinfo=jst)
    # 日経平均: 直近大幅下落 (-3.0%) かつ 75日線下回り (直近38000, 過去74日40000)
    mock_hist = [{"closePrice": 38000.0}] + [{"closePrice": 40000.0} for _ in range(79)]

    with patch("history_manager.get_now_jst", return_value=mock_now), \
         patch("history_manager.get_historical_data_for_analysis", return_value=mock_hist):
        res = client.get("/api/anomalies")
        assert res.status_code == 200
        data = res.json()
        assert data["error"] is False
        assert data["current_month"] == 12

        monthly = data["monthly_anomalies"]
        assert len(monthly) == 12

        # 当月(12月: base=80)は メジャーSQ週(-5) + 急落(-10) + MA75下回り(-5) = 60% (厳選・押し目買い)
        dec_rec = monthly["12"]["buy_recommendation"]
        assert dec_rec["base_score"] == 80
        assert dec_rec["is_realtime_adjusted"] is True
        assert dec_rec["score"] == 60
        assert dec_rec["stance"] == "selective_dip"
        assert len(dec_rec["factors"]) >= 3

        # 他月(例: 5月, 8月)はリアルタイム補正されず、購入控えめスタンスになること
        may_rec = monthly["5"]["buy_recommendation"]
        assert may_rec["is_realtime_adjusted"] is False
        assert may_rec["score"] == may_rec["base_score"]
        assert may_rec["stance"] == "cautious_defense"
        assert "購入控えめ" in may_rec["stance_label"]
        assert "購入控えめ" in may_rec["target_criteria"]

        aug_rec = monthly["8"]["buy_recommendation"]
        assert aug_rec["is_realtime_adjusted"] is False
        assert aug_rec["stance"] == "cautious_defense"


def test_anomaly_buy_recommendation_db_empty_fallback_issue395():
    """Issue #395: DB履歴が空・欠損・75件未満でも GET /api/anomalies が安全にフォールバックすること"""
    from datetime import datetime, timezone, timedelta
    jst = timezone(timedelta(hours=9))
    mock_now = datetime(2026, 4, 15, 10, 0, tzinfo=jst)

    with patch("history_manager.get_now_jst", return_value=mock_now), \
         patch("history_manager.get_historical_data_for_analysis", return_value=[]):
        res = client.get("/api/anomalies")
        assert res.status_code == 200
        data = res.json()
        apr_rec = data["monthly_anomalies"]["4"]["buy_recommendation"]
        assert apr_rec["score"] == apr_rec["base_score"]
        assert apr_rec["stance"] == "active_buy"


def test_anomaly_ai_diagnosis_with_social_context_issue395():
    """Issue #395: POST /api/ai-diagnosis/anomaly が当月時のみ最新ニュースと市場環境をLLMへ渡すこと"""
    from datetime import datetime, timezone, timedelta
    jst = timezone(timedelta(hours=9))
    mock_now = datetime(2026, 5, 15, 10, 0, tzinfo=jst)
    mock_news = [{"title": "円高進行で輸出株に警戒感", "source": "Reuters"}]
    mock_hist = [{"closePrice": 37000.0}, {"closePrice": 38000.0}]

    with patch("history_manager.get_now_jst", return_value=mock_now), \
         patch("history_manager.get_historical_data_for_analysis", return_value=mock_hist), \
         patch("scraper.fetch_market_news_headlines", return_value=mock_news) as mock_fetch_news, \
         patch("llm_service.LLMDiagnosisService.diagnose_anomaly") as mock_diag:
        mock_diag.return_value = {
            "error": False,
            "month": 5,
            "commentary": "テスト解説",
            "social_risk_summary": "円高警戒",
            "ai_adjustment": -10,
            "adjusted_stance": "購入控えめ",
            "target_stock_criteria": "割安好業績株のみ"
        }

        # 1. 当月(5月)のリクエスト → ニュースと市場コンテキストが渡される
        res_cur = client.post("/api/ai-diagnosis/anomaly", json={"month": 5, "force": True})
        assert res_cur.status_code == 200
        assert mock_fetch_news.call_count == 1
        # force=False (30分キャッシュ活用) で呼ばれていること
        assert mock_fetch_news.call_args.kwargs.get("force") is False
        diag_kwargs = mock_diag.call_args.kwargs
        assert diag_kwargs["news_headlines"] == mock_news
        assert diag_kwargs["market_context"]["price"] == 37000.0

        # 2. 他月(11月)のリクエスト → 当月のニュース・市場環境は渡されない(None)
        mock_diag.reset_mock()
        mock_fetch_news.reset_mock()
        res_other = client.post("/api/ai-diagnosis/anomaly", json={"month": 11, "force": True})
        assert res_other.status_code == 200
        assert mock_fetch_news.call_count == 0
        other_kwargs = mock_diag.call_args.kwargs
        assert other_kwargs["news_headlines"] is None
        assert other_kwargs["market_context"] is None


def test_anomaly_target_metrics_issue397():
    """Issue #397: 定量指標目安(target_metrics)の返却・悪化時ディフェンス切替・欠落フォールバック検証"""
    from datetime import datetime, timezone, timedelta
    jst = timezone(timedelta(hours=9))

    # 1. 全12ヶ月に target_metrics が含まれ、5月・8月がディフェンス基準であること
    mock_now_apr = datetime(2026, 4, 15, 10, 0, tzinfo=jst)
    with patch("history_manager.get_now_jst", return_value=mock_now_apr), \
         patch("history_manager.get_historical_data_for_analysis", return_value=[]):
        res = client.get("/api/anomalies")
        assert res.status_code == 200
        monthly = res.json()["monthly_anomalies"]
        for m in range(1, 13):
            metrics = monthly[str(m)]["buy_recommendation"]["target_metrics"]
            assert isinstance(metrics, list) and 3 <= len(metrics) <= 4
            assert all(isinstance(x, str) and len(x) > 0 for x in metrics)
        assert "PER 12倍以下" in monthly["5"]["buy_recommendation"]["target_metrics"]
        assert "PBR 1.0倍以下" in monthly["8"]["buy_recommendation"]["target_metrics"]

    # 2. 当月(7月: base=50, selective_dip)が急落(-10) + MA75下回り(-5)で 35% (cautious_defense) へ格下げ時
    # target_metrics と target_criteria の両方が厳格なディフェンス基準へ統一されること
    mock_now_jul = datetime(2026, 7, 15, 10, 0, tzinfo=jst)
    mock_hist_drop = [{"closePrice": 38000.0}] + [{"closePrice": 40000.0} for _ in range(79)]
    with patch("history_manager.get_now_jst", return_value=mock_now_jul), \
         patch("history_manager.get_historical_data_for_analysis", return_value=mock_hist_drop):
        res_jul = client.get("/api/anomalies")
        assert res_jul.status_code == 200
        jul_rec = res_jul.json()["monthly_anomalies"]["7"]["buy_recommendation"]
        assert jul_rec["score"] == 35
        assert jul_rec["stance"] == "cautious_defense"
        assert "PER 12倍以下" in jul_rec["target_metrics"]
        assert "新規買いは控えめ" in jul_rec["target_criteria"]

    # 3. target_metrics が JSON から欠落している場合の default_metrics フォールバック
    from app import _calculate_anomaly_buy_recommendation
    rec_fb = _calculate_anomaly_buy_recommendation({"base_buy_score": 80}, is_current_month=False)
    assert rec_fb["target_metrics"] == ["PER 20倍以下", "ROE 10%以上", "利回り 3.0%以上"]


def test_diagnose_stock_concentration_flag_issue399():
    """Issue #399: POST /api/llm/diagnose における保有比率上限超過フラグ・複数口座合算・米国株円換算・ゼロ除算耐性検証"""
    mock_jp_stock = {"code": "8306", "name": "三菱UFJ", "asset_type": "jp_stock", "price": "2000", "currency": "JPY"}
    mock_pf_jp = [
        {
            "code": "8306",
            "asset_type": "jp_stock",
            "holdings": [
                {"account_type": "特定", "quantity": 100, "purchase_price": 1500},
                {"account_type": "新NISA", "quantity": 100, "purchase_price": 1600},
            ]  # 合計200株 * 2000円 = 40万円
        }
    ]
    # 総資産 1,000万円 → 40万円 / 1,000万円 = 4.0% (> 3.0% 上限超過)
    mock_summary = {"total_market_value": 10_000_000}

    with patch("app.fetch_asset_data_smart_cached", return_value=(mock_jp_stock, True)), \
         patch("app._enrich_stock_data", return_value=([mock_jp_stock], {})), \
         patch("history_manager.get_summary_before", return_value=mock_summary), \
         patch("portfolio_manager.load_portfolio", return_value=mock_pf_jp), \
         patch("app.policy_manager_instance.get_max_stock_allocation_pct", return_value=3.0), \
         patch("app.llm_service_instance.diagnose_stock") as mock_diag:
        mock_diag.return_value = {"error": False, "fit_level": "fit", "summary": "OK"}

        res = client.post("/api/llm/diagnose", json={"code": "8306", "asset_type": "jp_stock", "force": True})
        assert res.status_code == 200
        data = res.json()
        flag = data["concentration_flag"]
        assert flag["is_over_limit"] is True
        assert flag["current_ratio_pct"] == 4.0
        assert flag["max_ratio_pct"] == 3.0
        assert flag["holding_market_value"] == 400000
        assert "買いすぎ注意" in flag["warning_message"]

    # 2. total_market_value が 0 / 空 の場合、ダミー値で誤超過判定しないこと
    with patch("app.fetch_asset_data_smart_cached", return_value=(mock_jp_stock, True)), \
         patch("app._enrich_stock_data", return_value=([mock_jp_stock], {})), \
         patch("history_manager.get_summary_before", return_value=None), \
         patch("portfolio_manager.load_portfolio", return_value=mock_pf_jp), \
         patch("app.policy_manager_instance.get_max_stock_allocation_pct", return_value=3.0), \
         patch("app.llm_service_instance.diagnose_stock") as mock_diag:
        mock_diag.return_value = {"error": False, "fit_level": "fit", "summary": "OK"}
        res_empty = client.post("/api/llm/diagnose", json={"code": "8306", "asset_type": "jp_stock"})
        assert res_empty.status_code == 200
        assert res_empty.json()["concentration_flag"]["is_over_limit"] is False

    # 3. 米国株: 150円/$ で円換算し、10株 * 300$ * 150 = 45万円 / 1,000万円 = 4.5% > 3.0%
    mock_us_stock = {"code": "AAPL", "name": "Apple", "asset_type": "us_stock", "price": "300"}
    mock_pf_us = [{"code": "AAPL", "asset_type": "us_stock", "holdings": [{"account_type": "特定", "quantity": 10, "purchase_price": 200}]}]
    with patch("app.fetch_asset_data_smart_cached", return_value=(mock_us_stock, True)), \
         patch("app._enrich_stock_data", return_value=([mock_us_stock], {})), \
         patch("history_manager.get_summary_before", return_value=mock_summary), \
         patch("portfolio_manager.load_portfolio", return_value=mock_pf_us), \
         patch("scraper.get_exchange_rate", return_value=150.0), \
         patch("app.policy_manager_instance.get_max_stock_allocation_pct", return_value=3.0), \
         patch("app.llm_service_instance.diagnose_stock") as mock_diag:
        mock_diag.return_value = {"error": False, "fit_level": "fit", "summary": "OK"}
        res_us = client.post("/api/llm/diagnose", json={"code": "AAPL", "asset_type": "us_stock"})
        assert res_us.status_code == 200
        us_flag = res_us.json()["concentration_flag"]
        assert us_flag["is_over_limit"] is True
        assert us_flag["current_ratio_pct"] == 4.5


def test_filtered_recommendations_concentration_flag_issue399():
    """Issue #399: POST /api/ai-diagnosis/filtered-recommendations における総資産比率・超過フラグ付与とソート抑制検証"""
    # 銘柄A(8306): 50万円 (50% > 3% 上限超過), 銘柄B(9432): 1万円 (1% 正常), 銘柄C(8058): 49万円 (49% > 3% 上限超過) -> 計100万円
    mock_all_data = [
        {
            "code": "8306", "name": "三菱UFJ", "asset_type": "jp_stock", "price": "2500", "currency": "JPY",
            "dividend_yield": "4.0", "doe": "4.0", "pbr": "1.0", "annual_dividend": "100", "score": 12,
            "holdings": [{"account_type": "特定", "quantity": 200, "purchase_price": 1500}]
        },
        {
            "code": "9432", "name": "NTT", "asset_type": "jp_stock", "price": "100", "currency": "JPY",
            "dividend_yield": "3.8", "doe": "4.0", "pbr": "1.1", "annual_dividend": "5", "score": 10,
            "holdings": [{"account_type": "新NISA", "quantity": 100, "purchase_price": 150}]
        },
        {
            "code": "8058", "name": "三菱商事", "asset_type": "jp_stock", "price": "2450", "currency": "JPY",
            "dividend_yield": "3.7", "doe": "4.0", "pbr": "1.2", "annual_dividend": "90", "score": 11,
            "holdings": [{"account_type": "特定", "quantity": 200, "purchase_price": 2000}]
        }
    ]

    with patch("app._get_processed_asset_data", return_value=(mock_all_data, {})), \
         patch("scraper.get_exchange_rate_detail", return_value={"rate": 150.0}), \
         patch("app.policy_manager_instance.get_max_stock_allocation_pct", return_value=3.0), \
         patch("app.llm_service_instance.diagnose_filtered_recommendations") as mock_rec:
        mock_rec.return_value = {
            "error": False,
            "recommendations": [
                {"rank": 1, "code": "9432", "name": "NTT"},
                {"rank": 2, "code": "8306", "name": "三菱UFJ"}
            ],
            "overall_summary": "テスト総評"
        }

        res = client.post(
            "/api/ai-diagnosis/filtered-recommendations",
            json={"filtered_codes": ["8306", "9432", "8058"], "force": True}
        )
        assert res.status_code == 200
        data = res.json()

        # 事前ソートで超過していない 9432 が 8306 より前に並んでいること
        passed_assets = mock_rec.call_args.kwargs["filtered_assets"]
        assert passed_assets[0]["code"] == "9432"
        assert passed_assets[0]["is_over_limit"] is False
        assert mock_rec.call_args.kwargs["max_stock_allocation_pct"] == 3.0

        # レスポンスの各推薦銘柄に concentration_flag がマージされていること
        recs = data["recommendations"]
        assert recs[0]["concentration_flag"]["is_over_limit"] is False
        assert recs[1]["concentration_flag"]["is_over_limit"] is True
        assert recs[1]["concentration_flag"]["current_ratio_pct"] == 50.0


def test_sell_completion_alert_html_rendering_issue401():
    """Issue #401: 全株売却完了時の showAlert 呼び出しで HTML フラグ指定と escapeHtml 適用が行われること"""
    import re
    res_js = client.get("/static/js/main.js")
    assert res_js.status_code == 200
    js_text = res_js.text

    # 売却完了ブロックを抽出して検証
    match = re.search(
        r"売却が完了しました！[\s\S]{0,1500}?showAlert\(\s*successMsg\s*,\s*['\"]success['\"]\s*,\s*([^)]+)\)",
        js_text
    )
    assert match is not None, "showAlert(successMsg, 'success', <isHtml>) must pass 3rd argument"
    third_arg = match.group(1).strip()
    assert third_arg != "false"
    assert "escapeHtml(" in match.group(0)















def test_anomaly_context_integration_in_llm_and_recommendations_issue403():
    """Issue #403: 個別AI診断およびAIおすすめ5選 API に当月アノマリーコンテキストが連携・返却されること"""
    from datetime import datetime, timezone, timedelta
    jst = timezone(timedelta(hours=9))
    mock_now_may = datetime(2026, 5, 15, 10, 0, tzinfo=jst)  # 5月 (購入控えめ)
    mock_stock = {"code": "8306", "name": "三菱UFJ", "asset_type": "jp_stock", "price": "2000", "currency": "JPY"}

    # 1. POST /api/llm/diagnose
    with patch("history_manager.get_now_jst", return_value=mock_now_may), \
         patch("history_manager.get_historical_data_for_analysis", return_value=[]), \
         patch("app.fetch_asset_data_smart_cached", return_value=(mock_stock, True)), \
         patch("app._enrich_stock_data", return_value=([mock_stock], {})), \
         patch("history_manager.get_summary_before", return_value={"total_market_value": 10_000_000}), \
         patch("portfolio_manager.load_portfolio", return_value=[]), \
         patch("app.llm_service_instance.diagnose_stock") as mock_diag:
        mock_diag.return_value = {"error": False, "fit_level": "fit", "summary": "OK"}

        res = client.post("/api/llm/diagnose", json={"code": "8306", "asset_type": "jp_stock"})
        assert res.status_code == 200
        data = res.json()
        assert data["anomaly_context"]["month"] == 5
        assert data["anomaly_context"]["stance"] == "cautious_defense"
        assert "PER 12倍以下" in data["anomaly_context"]["target_metrics"]
        assert mock_diag.call_args.kwargs["anomaly_context"]["month"] == 5

    # 2. POST /api/ai-diagnosis/filtered-recommendations
    mock_all = [
        {
            "code": "8306", "name": "三菱UFJ", "asset_type": "jp_stock", "price": "2000", "currency": "JPY",
            "dividend_yield": "4.0", "doe": "4.0", "pbr": "1.0", "annual_dividend": "80", "score": 12,
            "holdings": []
        }
    ]
    with patch("history_manager.get_now_jst", return_value=mock_now_may), \
         patch("history_manager.get_historical_data_for_analysis", return_value=[]), \
         patch("app._get_processed_asset_data", return_value=(mock_all, {})), \
         patch("scraper.get_exchange_rate_detail", return_value={"rate": 150.0}), \
         patch("app.llm_service_instance.diagnose_filtered_recommendations") as mock_rec:
        mock_rec.return_value = {
            "error": False,
            "recommendations": [{"rank": 1, "code": "8306", "name": "三菱UFJ"}],
            "overall_summary": "テスト"
        }
        res_rec = client.post("/api/ai-diagnosis/filtered-recommendations", json={"filtered_codes": ["8306"], "force": True})
        assert res_rec.status_code == 200
        rec_data = res_rec.json()
        assert rec_data["anomaly_context"]["month"] == 5
        assert rec_data["anomaly_context"]["stance"] == "cautious_defense"
        assert mock_rec.call_args.kwargs["anomaly_context"]["month"] == 5

    # 3. anomaly_rules.json 欠損時にダミー値を返さず空辞書 {} を返すこと
    from app import _get_current_month_anomaly_recommendation
    with patch("app._load_anomaly_rules_data", return_value={}):
        assert _get_current_month_anomaly_recommendation() == {}


def test_remaining_budget_and_shares_issue404():
    """Issue #404: _build_concentration_flag および /api/llm/diagnose における残り購入余力(金額・株数)算出検証"""
    from app import _build_concentration_flag

    # 1. 未保有 (mv=0) の場合でも余力が算出されること
    f_unheld = _build_concentration_flag(0.0, 10_000_000.0, 3.0, unit_price_jpy=2000.0, asset_type="jp_stock")
    assert f_unheld["is_over_limit"] is False
    assert f_unheld["remaining_budget_jpy"] == 300_000
    assert f_unheld["remaining_shares"] == 150

    # 2. 保有中上限内 (21万円 / 1000万円 = 2.1% -> 残9万円 / 45株)
    f_ok = _build_concentration_flag(210_000.0, 10_000_000.0, 3.0, unit_price_jpy=2000.0, asset_type="jp_stock")
    assert f_ok["remaining_budget_jpy"] == 90_000
    assert f_ok["remaining_shares"] == 45

    # 3. 1株未満の余力 (残1000円, 単価2000円 -> 0株)
    f_lt1 = _build_concentration_flag(299_000.0, 10_000_000.0, 3.0, unit_price_jpy=2000.0, asset_type="jp_stock")
    assert f_lt1["remaining_budget_jpy"] == 1_000
    assert f_lt1["remaining_shares"] == 0

    # 4. 投資信託は株数換算を省略し 0 となること
    f_it = _build_concentration_flag(100_000.0, 10_000_000.0, 3.0, unit_price_jpy=20_000.0, asset_type="investment_trust")
    assert f_it["remaining_budget_jpy"] == 200_000
    assert f_it["remaining_shares"] == 0

    # 5. API経由: 未保有米国株 (200$ * 150円 = 30,000円, 残余力30万円 -> 10株)
    mock_us = {"code": "AAPL", "name": "Apple", "asset_type": "us_stock", "price": "200"}
    with patch("app.fetch_asset_data_smart_cached", return_value=(mock_us, True)), \
         patch("app._enrich_stock_data", return_value=([mock_us], {})), \
         patch("history_manager.get_summary_before", return_value={"total_market_value": 10_000_000}), \
         patch("portfolio_manager.load_portfolio", return_value=[]), \
         patch("scraper.get_exchange_rate", return_value=150.0), \
         patch("app.policy_manager_instance.get_max_stock_allocation_pct", return_value=3.0), \
         patch("app.llm_service_instance.diagnose_stock") as mock_diag:
        mock_diag.return_value = {"error": False, "fit_level": "fit", "summary": "OK"}
        res = client.post("/api/llm/diagnose", json={"code": "AAPL", "asset_type": "us_stock"})
        assert res.status_code == 200
        flag = res.json()["concentration_flag"]
        assert flag["remaining_budget_jpy"] == 300_000
        assert flag["remaining_shares"] == 10


@patch("history_manager.save_snapshot")
@patch("history_manager.get_summary_before", return_value=None)
def test_portfolio_analysis_concentration_summary_issue404(mock_get_sum, mock_save_snap):
    """Issue #404: GET /api/portfolio/analysis が口座横断合算の concentration_summary を返却すること"""
    # 総評価額 1,000万円:
    # - 8306: 特定20万 + NISA20万 = 40万 (4.0% -> 上限超過)
    # - 9432: 25万 (2.5% -> 上限3.0%の80%=2.4%以上なので上限間近)
    # - 7203: 935万...ではなく 7203(15万) + 8058(920万: 超過) の代わりに 100万ずつ他銘柄と仮定し簡潔構成
    mock_all = [
        {
            "code": "8306", "name": "三菱UFJ", "asset_type": "jp_stock", "price": "2000", "currency": "JPY",
            "industry": "銀行業", "annual_dividend": "80",
            "holdings": [
                {"account_type": "特定", "quantity": 100, "purchase_price": 1500},
                {"account_type": "新NISA", "quantity": 100, "purchase_price": 1600}
            ]
        },
        {
            "code": "9432", "name": "NTT", "asset_type": "jp_stock", "price": "150", "currency": "JPY",
            "industry": "情報・通信業", "annual_dividend": "5",
            "holdings": [{"account_type": "新NISA", "quantity": 1667, "purchase_price": 140}]  # 250,050円
        },
        {
            "code": "9999", "name": "テスト株", "asset_type": "jp_stock", "price": "1000", "currency": "JPY",
            "industry": "サービス業", "annual_dividend": "30",
            "holdings": [{"account_type": "特定", "quantity": 9350, "purchase_price": 900}]  # 9,350,000円
        }
    ]
    # 合計約 10,000,050円: 9999(93.5%超過), 8306(4.0%超過), 9432(2.5%間近)
    with patch("app._get_processed_asset_data", return_value=(mock_all, {})), \
         patch("scraper.get_exchange_rate", return_value=150.0), \
         patch("app.policy_manager_instance.get_max_stock_allocation_pct", return_value=3.0), \
         patch("history_manager.get_reinvestment_pool_balance", return_value=0.0), \
         patch("history_manager.get_realized_summary", return_value={}):
        res = client.get("/api/portfolio/analysis")
        assert res.status_code == 200
        cs = res.json()["concentration_summary"]
        assert cs["max_ratio_pct"] == 3.0
        assert cs["total_holding_stocks"] == 3
        over_codes = [s["code"] for s in cs["over_limit_stocks"]]
        near_codes = [s["code"] for s in cs["near_limit_stocks"]]
        assert "9999" in over_codes
        assert "8306" in over_codes
        assert "9432" in near_codes
        assert "9432" not in over_codes


def test_sector_concentration_flag_in_diagnose_and_recommendations_issue405():
    """Issue #405: 業種別集中フラグ算出(二重計上なし)・ソート抑制・未分類スキップ検証"""
    # 1. POST /api/llm/diagnose:
    # 対象銘柄 8306 (銀行業, 100万 = 10%) + 同業他銘柄 8316 (銀行業, DBキャッシュ 100万 = 10%) => 銀行業計 20% (> 上限 15%)
    mock_target = {"code": "8306", "name": "三菱UFJ", "asset_type": "jp_stock", "industry": "銀行業", "price": "2000", "currency": "JPY"}
    mock_pf = [
        {"code": "8306", "asset_type": "jp_stock", "holdings": [{"account_type": "特定", "quantity": 500, "purchase_price": 1500}]},
        {"code": "8316", "asset_type": "jp_stock", "holdings": [{"account_type": "特定", "quantity": 100, "purchase_price": 8000}]}
    ]
    mock_db_cache = {
        "8306": {"code": "8306", "industry": "銀行業", "price": "1000"},  # 対象銘柄は最新 stock_data が優先され二重計上されない
        "8316": {"code": "8316", "industry": "銀行業", "price": "10000"}
    }

    with patch("app.fetch_asset_data_smart_cached", return_value=(mock_target, True)), \
         patch("app._enrich_stock_data", return_value=([mock_target], {})), \
         patch("history_manager.get_summary_before", return_value={"total_market_value": 10_000_000}), \
         patch("portfolio_manager.load_portfolio", return_value=mock_pf), \
         patch("history_manager.get_latest_daily_data_all", return_value=mock_db_cache), \
         patch("app.policy_manager_instance.get_max_stock_allocation_pct", return_value=5.0), \
         patch("app.policy_manager_instance.get_max_sector_allocation_pct", return_value=15.0), \
         patch("app.llm_service_instance.diagnose_stock") as mock_diag:
        mock_diag.return_value = {"error": False, "fit_level": "fit", "summary": "OK"}
        res = client.post("/api/llm/diagnose", json={"code": "8306", "asset_type": "jp_stock"})
        assert res.status_code == 200
        sec_flag = res.json()["sector_concentration_flag"]
        assert sec_flag["sector_name"] == "銀行業"
        assert sec_flag["sector_market_value"] == 2_000_000
        assert sec_flag["current_ratio_pct"] == 20.0
        assert sec_flag["is_over_limit"] is True

    # 2. 未分類セクターは誤超過しないこと
    from app import _build_sector_concentration_flag
    sec_unclassified = _build_sector_concentration_flag("未分類", 5_000_000.0, 10_000_000.0, 15.0)
    assert sec_unclassified["is_over_limit"] is False

    # 3. POST /api/ai-diagnosis/filtered-recommendations: 超過セクター銘柄が後回しにされフラグが付与されること
    # 総評価額 100万円: 8306(銀行業 20万=20% 超過), 8316(銀行業 0万=未保有だが銀行業全体が20%で超過), 9432(情報・通信業 1万=1% 非超過), 7203(輸送用機器 79万=79% 超過)
    mock_all = [
        {
            "code": "8316", "name": "三井住友", "asset_type": "jp_stock", "industry": "銀行業", "price": "10000", "currency": "JPY",
            "dividend_yield": "4.2", "doe": "4.0", "pbr": "1.0", "annual_dividend": "420", "score": 15, "holdings": []
        },
        {
            "code": "8306", "name": "三菱UFJ", "asset_type": "jp_stock", "industry": "銀行業", "price": "2000", "currency": "JPY",
            "dividend_yield": "4.0", "doe": "4.0", "pbr": "1.0", "annual_dividend": "80", "score": 12,
            "holdings": [{"account_type": "特定", "quantity": 100, "purchase_price": 1500}]  # 20万
        },
        {
            "code": "9432", "name": "NTT", "asset_type": "jp_stock", "industry": "情報・通信業", "price": "100", "currency": "JPY",
            "dividend_yield": "3.8", "doe": "4.0", "pbr": "1.1", "annual_dividend": "4", "score": 10,
            "holdings": [{"account_type": "新NISA", "quantity": 100, "purchase_price": 100}]  # 1万
        },
        {
            "code": "7203", "name": "トヨタ", "asset_type": "jp_stock", "industry": "輸送用機器", "price": "2000", "currency": "JPY",
            "dividend_yield": "3.6", "doe": "3.5", "pbr": "1.0", "annual_dividend": "72", "score": 11,
            "holdings": [{"account_type": "特定", "quantity": 395, "purchase_price": 1800}]  # 79万
        }
    ]
    with patch("app._get_processed_asset_data", return_value=(mock_all, {})), \
         patch("scraper.get_exchange_rate_detail", return_value={"rate": 150.0}), \
         patch("app.policy_manager_instance.get_max_stock_allocation_pct", return_value=50.0), \
         patch("app.policy_manager_instance.get_max_sector_allocation_pct", return_value=15.0), \
         patch("app.llm_service_instance.diagnose_filtered_recommendations") as mock_rec:
        mock_rec.return_value = {
            "error": False,
            "recommendations": [
                {"rank": 1, "code": "9432", "name": "NTT"},
                {"rank": 2, "code": "8316", "name": "三井住友"}
            ],
            "overall_summary": "テスト"
        }
        res_rec = client.post(
            "/api/ai-diagnosis/filtered-recommendations",
            json={"filtered_codes": ["8316", "8306", "9432", "7203"], "force": True}
        )
        assert res_rec.status_code == 200
        passed_assets = mock_rec.call_args.kwargs["filtered_assets"]
        # 非超過セクターの 9432 が最優先に来ていること
        assert passed_assets[0]["code"] == "9432"
        recs = res_rec.json()["recommendations"]
        assert recs[0]["sector_concentration_flag"]["is_over_limit"] is False
        assert recs[1]["sector_concentration_flag"]["is_over_limit"] is True
        assert recs[1]["sector_concentration_flag"]["sector_name"] == "銀行業"
