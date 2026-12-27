# Magic Shell Discord Bot aka 神奇海螺

Discord bot with voice greetings, team splitting, OpenAI responses, Fish Audio
TTS, and a Quart dashboard.

## Structure

- `main.py`: process entrypoint
- `bot/app.py`: application composition and lifecycle
- `bot/events/`: Discord event handlers
- `bot/commands/`: text and slash commands
- `services/`: AI, audio, TTS, asset, and team logic
- `repositories/`: Replit DB access
- `web/`: dashboard application
- `voice_interject/`: voice capture, transcription, replies, scheduling and dashboard settings

## Required environment variables

- `BOT_TOKEN`
- `OPEN_AI_API_KEY`
- `FISH_AUDIO_API_KEY`

Optional settings include `FISH_REFERENCE_ID`, `PORT`,
`DASHBOARD_HOST`, and `ASSET_ROOT`.

Run the bot with `python main.py`.

This bot is made with Discord.py and may not be copied for commercial use or
distribution.

&copy; 2023 All Rights Reserved.

## Replit 測試

1. 在測試工作區切到 PR 分支，確認沒有另一個程序使用同一個 Discord Bot。
2. 在 Replit Secrets 設好上方三個必要變數。另設獨立的 `DASHBOARD_ADMIN_TOKEN`
   管理語音設定，請使用隨機產生的英數字串。未設定時，正式程式不啟動自動排程，
   語音設定 API 也不開放。不要將金鑰貼進 PR 或提交到 Git。
3. 確認 Replit DB、FFmpeg、libopus 可用，Discord 已開啟成員及訊息內容 intents。
   執行 `poetry install --no-root` 和 `poetry run python -m unittest discover -s tests`。
4. 使用 Replit Run 啟動 `main.py`，開啟預覽網址的 `/voice`，先確認排程關閉。
   在取得同意的測試頻道完成下列手動測試，再啟用單一頻道驗證倒數及自動退出。
   測試結束後關閉排程並儲存。設定會保留在該 Replit DB。

## 第一階段語音接收測試

部署時執行 `poetry install --no-root`，再依原流程啟動機器人。需要可存取
GitHub 以安裝鎖定版本的 `voice-recv-dave`，主機也需要 libopus。
Linux 若無法自動找到 libopus，請將 `OPUS_PATH` 設為含有 `libopus.so` 的目錄。
機器人需能讀取訊息內容、回覆文字、查看及連線至測試頻道，且未被伺服器拒聽。

1. 兩位測試者加入同一個一般語音頻道，等待歡迎音效播完。
2. 在雙方都能讀寫的測試文字頻道輸入 `!listen`。測試結果也會顯示在此處。
3. 包含發起人在內的每位真人都要在 60 秒內於同一文字頻道輸入 `!listen yes`。
4. 等海螺回覆「語音連線已就緒」，兩人輪流說話並短暫同時說話。約 8 秒後海螺應退出，
   並分別列出兩人的非靜音音框秒數。此數值可能包含背景噪音，不能判定語意或音質。
5. 再次發起測試，確認 `!listen stop`、成員進出會取消測試，
   並檢查原有的歡迎及離開音效仍能播放。

同一伺服器一次只能進行一場測試。參與者或有管理伺服器權限的成員可取消。
每位有音訊的使用者會產生獨立的 48 kHz、16-bit、雙聲道 WAV，
僅在記憶體內處理，結束後捨棄。此指令不呼叫外部辨識、聊天或語音合成 API。

離線測試可執行 `poetry run python -m unittest discover -s tests -v`。

### 本機單人診斷

以 `poetry run python test_voice.py` 啟動獨立測試 Bot。它從專案根目錄的
`.env` 或環境變數讀取 `BOT_TOKEN`。在每條測試指令前實際標記 Bot，
例如 `@test_bot !listen` 和 `@test_bot !listen yes`。不需要開啟訊息內容特權。

只在需要核對音訊時加上 `--diagnose-user 使用者ID`。此模式只接受指定使用者，
同意後將其單人 WAV 暫存到專案的 `.venv/listen-*.wav`。正常退出時或 10 分鐘後
自動刪除，強制終止程序可能留下檔案。日誌的解密總數包含頻道中其他 Bot 的封包，
WAV 則只包含受測使用者的音軌。

升級 discord.py 或 davey 時須重新確認 `voice_interject/connection.py` 中的
金鑰切換流程，避免與未來版本重複處理。

## 第二階段語音轉文字

正式程式從環境變數讀取 `OPEN_AI_API_KEY`。本機單人測試可將金鑰放在
專案根目錄的 `.env`，用 `poetry run python test_voice.py --stt-user 使用者ID`
啟動。使用者 ID 是 Discord 數字帳號 ID。預設使用 `gpt-transcribe`，
可透過 `STT_MODEL` 選擇支援音訊轉錄和 prompt 的模型。

1. 在測試文字頻道傳送 `@test_bot !listen stt`。正式程式可直接用 `!listen stt`。
2. 全部真人於同一文字頻道輸入 `@test_bot !listen yes` 同意。正式程式用 `!listen yes`。
3. 等待就緒提示後說話 8 秒。機器人退出語音後，會在原文字頻道貼出逐字稿。
   請先確認誰能閱讀該頻道。使用 `!listen stop` 可中止，已送出的請求無法撤回。

每人獨立偵測語音，過濾短於 240 毫秒的人聲，約 600 毫秒以上的停頓會切段。
每段保留少量前後音訊，最多同時向 OpenAI 發出三個付費轉錄請求。
逐字稿依估計的開口時間排列，時間相對於本次收音起點，並非逐字時間戳。
本機不保存 WAV 或將逐字稿寫入日誌檔。Discord 會保留機器人貼出的訊息。
純收音指令 `!listen` 仍可使用，不會送出音訊。

## 第三階段手動語音回覆

本機需有 FFmpeg 並在 `.env` 設定 `BOT_TOKEN`、`OPEN_AI_API_KEY`、
`FISH_AUDIO_API_KEY`。使用 `poetry run python test_voice.py --reply-user 使用者ID`
啟動單人測試。正式程式使用同名環境變數，支援多位真人。

1. 在語音頻道中，於測試文字頻道傳送 `@test_bot !listen reply`。
2. 確認提示後，所有參與者於同一文字頻道輸入 `@test_bot !listen yes`。
   正式程式省略標記。可用 `!listen stop` 取消。
3. 就緒後說話 8 秒。海螺停止收音，留在原頻道等候回覆，播放完後退出。

此模式將人聲片段送往 OpenAI，依講者整理暱稱、逐字稿片段與相對時間。阿致每輪只接一個重點，
優先回答直接問他的問題，或順著大家正在聊的話題接一兩句，最多 70 字。
僅回覆文字送往 Fish Audio，不會在文字頻道貼逐字稿或保存語音檔。
文字聊天、迎新和語音接話統一使用 `gpt-6-luna`，不讀取舊的 `OPEN_AI_MODEL` 或 `VOICE_CHAT_MODEL`。
可用 `FISH_REFERENCE_ID` 指定海螺音色。語音辨識仍使用獨立的 `STT_MODEL`。
手動回話與自動插嘴都會在沒有清楚人聲時主動破冰，仍會產生 Chat 與 TTS 費用。
若只有部分轉錄成功，就依可用片段接話。有逐字稿但沒有合適的回覆或 Chat 失敗時，略過這輪播放。
只有完全沒有逐字稿且 Chat 無法提供台詞時才使用備用破冰句。
取消、成員變動或語音連線中斷時停止。單次手動測試不會啟用排程。

## Dashboard 隨機插嘴

本機執行 `poetry run python test_voice.py --reply-user 使用者ID --dashboard`，
開啟 [本機設定頁](http://127.0.0.1:8765/voice)。本機設定存於
`.voice-settings/`。單人限制僅適用手動測試，自動排程依 Dashboard 的設定執行。
正式環境在主機設定獨立的 `DASHBOARD_ADMIN_TOKEN`，透過 HTTPS 從 Dashboard
選取「隨機插嘴管理與即時日誌」，使用該密碼進入。正式設定保存在 Replit DB，不與本機同步。

管理頁每兩秒同步日誌。系統事件來自整台 Bot，語音辨識文字、暱稱、送給 Chat 的對話、
回覆與 TTS 合成和播放結果可依目前伺服器或全部伺服器與頻道顯示，並標示來源。請先告知成員這些內容可供管理員查看。
此面板在記憶體中共保留最近 500 行事件，語音對話最多保留 15 分鐘，重啟即清除。
可取消「跟隨最新」閱讀先前的紀錄，並篩選語音事件或警告與錯誤。

每個伺服器初始關閉，沒有預選頻道。先取得成員同意，再勾選允許的頻道、
指定最低真人數（至少 1）、開啟排程並儲存。自動模式不逐次詢問同意，
也會處理之後加入的成員。每輪使用與手動語音回覆相同的付費服務，尚未設月費上限。

各伺服器可設定每次自動收音 1～60 秒。新排程預設 15 秒，已有排程未指定時沿用 8 秒。
手動測試仍為 8 秒。收音較長可能增加轉錄用量與等待時間。
可用分鐘或秒設定最短與最長間隔（1 秒至 24 小時），兩者相同即為固定間隔。
舊設定預設 3～7 分鐘。儲存、重啟或每輪結束後重新計時。設定頁會顯示下次
預計進入的台灣時間和即時倒數，每 5 秒同步排程。只有符合最低真人數、具備檢視、連線及發言
權限的已選頻道會進入抽選。排除 AFK 與垃圾車，忙碌或沒有合適頻道則跳過。
儲存變更會中止該伺服器當前的自動回覆，手動指令獨立運作。

### 語音常駐

在 `/voice` 勾選頻道的「插嘴」後可加選「常駐」，預設關閉。啟用自動插嘴並儲存後，
每台伺服器優先加入列表中第一個人數達標的常駐頻道，加入後重新倒數。
待機時停止收音器，僅在排程到點時限時收音，回話後保留連線。常駐時只播放同頻道的問候音效。
人數不足時暫停插嘴，空房連續 60 秒後離開。關閉排程或取消常駐並儲存也會離開。
只取消常駐仍可能在排程到點時短暫加入，若要完全停用該頻道的自動插嘴，請取消「插嘴」。
