## Gemini 連携
- Gemini（`agy`）への依頼は、必ず `/gemini` の窓口（`{{BRIDGE_HOME}}/gemini_bridge.py`）を通す。`agy` を直接呼ばない。
- 使うのは、ユーザーが頼んだとき、聞き取りで選ばれた作業、または `/init_cooperation_gemini` で自動利用（`auto`）を許可したプロジェクトだけ（内容が Google に送信されるため）。`--asked` は、ユーザーが頼んだときと聞き取りで選ばれたときだけ付ける。
- 返答はそのまま採用せず、実際のファイルとテストで確かめる。失敗したら繰り返さず、報告して Claude だけで続ける。
