# 台鐵自動查票與訂位助手：流程與介面筆記

首次安裝與跨平台使用請先閱讀 [專案使用說明](../README.md)。本文件補充執行行為與網站介面。

預設目標：**2026/09/28，10:00～16:00 出發，彰化→新竹，每次一張一般座，全票，預設累計一張，車種不限、接受同班車換座、不指定座位。**

自動流程：填表 → 查詢 → 無票以最短 10 秒的查詢間隔再查 → 有車次時選目前顯示列表中最早且符合條件的直達車 → 送出一次訂位 → 取得成功訊息及訂票代碼 → 選全票 → 選車站窗口／超商付款 → 確認最終未付款頁 → 保存本張代碼 → 未達累計目標則再查，達目標停止並通知。**不付款、不加購、不自動取消**。需要人工驗證或結果不明時暫停。因此正常流程可自動查詢及訂位，但不能保證在網站要求驗證時也完全無人操作。

## Arch 執行

解壓後進入 tra_helper 目錄：

```bash
sudo pacman -S --needed chromium python python-pip
python -m venv .venv
source .venv/bin/activate
python -m pip install playwright
python tra_helper.py --browser /usr/bin/chromium --interval 10
```

使用系統 Chromium，無需 playwright install-deps。需有桌面環境。
身分證只在本機輸入，程式不寫入檔案。不需要把身分證傳給他人。

其他選項：

```bash
# 只查票，不自動訂位
python tra_helper.py --browser /usr/bin/chromium --no-auto-book
# 更低頻查詢
python tra_helper.py --browser /usr/bin/chromium --interval 180
```

預設 --interval 10、--auto-book、--max-attempts 0。0 表示沒有固定查詢次數上限，持續到成功、需要接手、手動停止或乘車時段結束。可用 --max-attempts 60 限制次數；--interval 最低 10 秒。
--no-allow-seat-change 可取消中途換座；--types 可限制車種（見 --help）。

## 執行範例：彰化到台北

```bash
.venv/bin/python tra_helper.py --date 2026/09/28 --destination 台北 --start 10:00 --end 18:00 --target-tickets 5 --captcha-ocr
```

每張全票、累計五張後停止。目的地及時段由參數指定；省略參數仍採原本新竹、10:00～16:00 設定。台北紀錄使用 `20260928-3360-1000*.json`，不會覆寫新竹紀錄，也不會自動取消既有票。

## 累計五張

```bash
.venv/bin/python tra_helper.py --date 2026/09/28 --start 10:00 --end 16:00 --target-tickets 5 --captcha-ocr
```

`--target-tickets` 接受 1～5，預設仍是 1。每次訂一張，允許同班車；不等待湊足五個座位，也不保證同車廂或相鄰。每張確認全票與最終未付款頁並保存後，才依原查詢間隔繼續。任何不明訂位、驗證失敗或後續流程未完成都停止。已訂票即使自行取消也不會自動補訂；需核對並處理本機紀錄。

## 英數字圖片驗證碼 OCR

在本專案已安裝的虛擬環境執行：

```bash
cd train/tra_helper
.venv/bin/python tra_helper.py --captcha-ocr
```

程式會先讀取 `OPENROUTER_API_KEY` 環境變數；未設定時，在本機終端隱藏輸入 Key，接著輸入身分證。Key 不寫入檔案、不輸出到紀錄。仍有 pending 或未完成票種的 booked 紀錄時會先停止；完成的訂位計入累計目標，不能跳過防重複檢查。

預設模型為 `qwen/qwen3-vl-235b-a22b-instruct`，可用 `--captcha-model MODEL_ID` 或 `TRA_CAPTCHA_MODEL` 更換。需有可用的 OpenRouter Key、額度與支援圖片輸入的模型。只實作 OpenRouter，沒有將 CAPTCHA 送往 OpenAI API。介面依照 [OpenRouter 圖片輸入文件](https://openrouter.ai/docs/guides/overview/multimodal/image-understanding)。已用此模型通過圖片驗證並建立真實訂位；完整全票與未付款流程亦已實測。這次實測不能保證未來的辨識率或訂位成功率。

流程：偵測唯一的圖片和輸入框 → 以 canvas 讀取已載入驗證碼的原始像素（不重新下載圖片） → 傳給模型 → 檢查回覆為指定長度的 ASCII 英數字 → 核對頁面及圖片未變更 → 填入 → 接續原查詢／訂位按鈕。若按下按鈕後才出現驗證彈窗，且查詢／訂位 POST 尚未送出，會辨識後按彈窗內唯一的確認按鈕。

- 每輪查詢及訂位步驟各最多辨識一次，預設逾時 20 秒；模型拒絕、回覆不合格式、API 錯誤或驗證仍未完成時暫停，不自動換模型或重試。
- 預設按欄位 `maxlength` 檢查字數，無此屬性時接受 4～8 碼；可用 `--captcha-length 4` 明確指定，大小寫保持模型原樣。
- 預設圖片與答案只保留在記憶體；僅明確使用 `--ocr-diagnostics DIR` 時保存至指定本機資料夾，偵錯後請刪除。不傳送整頁截圖、身分證、Cookie 或網站 token。辨識期間仍可用 `p`／`q` 暫停或停止；若 API 已送出，服務端仍可能計費，回覆不會再被填入。
- **已送出訂位 POST 或已有 pending 紀錄時，不自動再送一次。** 只有已觀察的「驗證碼驗證失敗」完整訊息與預期回應狀態／頁面相符，才將紀錄歸檔為拒絕並停止；其他再次驗證或未知訊息保留 pending，需先查訂位結果。此功能不自動清除既有 pending 紀錄。
- 互動式 reCAPTCHA 不送交 OCR，交由本人處理。

預設辨識 `#verifyCode` 等欄位、具有 captcha 名稱的圖片或 `#secondVerification` 內的圖片。網站結構不同或有多個候選時會暫停，並可指定 CSS selector，例如（需換成實際頁面的 ID）：

```bash
.venv/bin/python tra_helper.py --captcha-ocr --captcha-length 4 \
  --captcha-input-selector '#verifyCode' \
  --captcha-image-selector '#captchaImg' \
  --captcha-submit-selector '#secondVerification button[type="submit"]'
```

現場已確認選車頁的英數字圖片是 `#codeimg`，欄位是 `#verifyCode`，送出使用原頁的「下一步：選擇票種」，並非另有驗證確認彈窗。上述其他 ID 為通用設定範例，不保證與每次出現的頁面相同。已用本機 Chromium 頁面測試圖片擷取、圖片更新、欄位填入與確認按鈕操作。

## 操作與停止條件

- 有公告時自行閱讀並關閉，回終端輸入 `c` 後繼續。
- 辨識到本次實測的無票訊息會自動重查，不用逐次按 Enter。
- 未知訊息會暫停；只有確認確實無票且未產生訂單時，才用 `n` 學習無票錯誤框的完整文字。
- 預設驗證由本人處理；加上 `--captcha-ocr` 可啟用上述英數字圖片辨識。若辨識失敗或出現互動式驗證，仍會暫停。
- 每張訂位完成會響鈴；有 notify-send 時發桌面通知。未達累計目標則繼續查下一張，達目標留在成功頁，付款或取消由你處理。
- `p` 暫停、`c` 從已知狀態繼續、`d` 匯出介面名稱紀錄、`q` 關閉；關閉程式不會取消已訂位車票。

### 瀏覽器錯誤與驗證碼

舊版的 `route.abort()` 預設會使 Chromium 顯示 `ERR_FAILED`，因此此畫面不一定代表台鐵網站故障。查詢太快、超過次數上限，或已存在尚未確認的紀錄或已達訂位目標時，助手也會主動攔截請求。新版會在終端明確顯示「助手已在本機攔截請求，未送往網站」及原因，瀏覽器對應錯誤為 `ERR_BLOCKED_BY_CLIENT`；真正的網路失敗則顯示瀏覽器錯誤碼。

pending 只表示訂位送出前已保存防重複紀錄，不能當作成功或失敗的證明。請先透過官網查訂票紀錄；不要直接刪除紀錄重新訂票。更新程式不會套用至已啟動的程序，也不會替你重啟。

未啟用 OCR 或辨識失敗時，驗證碼由本人在原瀏覽器完成。若已選車但尚未送出訂位，完成驗證後依終端提示手動按「下一步：選擇票種」；若已有 pending 紀錄，先查訂位結果。

## 避免重複訂位與網站負載

- 單一瀏覽器、單一程序；同 OS 帳號使用單實例鎖。
- 每次查詢 POST 至少間隔 10 秒，從真正送出時檢查；上一輪尚未回應時不送新查詢，也不在慢回應後補送積欠次數。載入與填表耗時可能使實際間隔超過 10 秒。
- 若指定最多查詢次數，到達上限就停止；最晚在乘車時段結束時停止。
- 403、429、伺服器錯誤、網路失敗、未知結果均停止，不連續重試；伺服器有 Retry-After 時會顯示等待資訊，不自行重啟或換 IP。
- **每次選車結果只送出一次訂位 POST。** 送出前先保存 pending 紀錄；若逾時或未辨識結果，停止並要求先查訂票紀錄。唯一自動恢復例外：HTTP 200 訂位回應頁的錯誤框精確符合現場驗證的「該區間剩餘座位不足」（可帶既定的輸入資料錯誤提示）。此時把紀錄保存為 `archive/*.sold-out-*.json`，再開始新一輪查票；不在原頁重送。精確符合已觀察回應的驗證失敗則歸檔為 `archive/*.captcha-rejected-*.json` 並停止，不自動重試。其他錯誤、含額外未知訊息或不明結果均保留 pending。
- 成功後保存訂票代碼與車次，不含身分證。預設位置為 `~/.local/state/tra-ticket-helper/YYYYMMDD-3360-1210.json`（或 XDG_STATE_HOME 下）；第二張起為同檔名前綴的 `-order-2.json`、`-order-3.json` 等，各自保留訂票代碼。
- 同日期路線有 pending 或未完成票種的 booked 時停止；完整 booked 計入目標。`--target-tickets 5` 表示包含既有紀錄在內共 5 張，不是每次啟動再加 5 張。只有查證沒有訂單或已取消，才可移除相應紀錄。
- 網頁圖片、JS 與正常驗證會產生一般請求；10 秒並非對所有網頁 HTTP 資源的限制。
- 程式每 250 毫秒處理本機瀏覽器事件，並不會每 250 毫秒查票。

## 現場流程驗證

已在 Arch Linux 桌面實測：圖片驗證、Python 建立訂位、全票確認、車站／超商付款方式、最終未付款頁，以及官網訂票紀錄查詢。後續也已實際執行逐張訂位與累計計數。個人訂票代碼、身分證與訂位截圖不包含在倉庫內。

**按下「下一步：選擇票種」不代表成功。** 必須有「訂票成功」及訂票代碼；取得代碼時先保存訂位，避免後續選票種失敗造成再次訂票。只有最終全票及未付款頁都核對完成，才記錄 `ui_stage: complete`。驗證失敗不會當成完成訂位。

程式保留 2026/09/28 預設日期，使用時請明確指定實際日期；頁面結構改變時停止。

2026/09/27 現場檢查發現：選車頁在 `window.onload` 後還會非同步呼叫背景驗證，失敗時才顯示 `#verifyCode` 和 `#codeimg`。腳本現已改為先選車、等驗證判定完成，再處理圖片並送出；不再把 DOMContentLoaded 當作可送出訂位的依據。等待超過 30 秒會暫停，不產生 pending 訂位。可用 `--debug-port 9223` 開啟僅本機使用的 Chromium 偵錯介面供現場監看，預設關閉。
離線測試不連台鐵、不呼叫真實 LLM API。完整主迴圈測試以假瀏覽器與虛擬時鐘，涵蓋查詢／訂位、限流、防重複、圖片驗證彈窗、模型拒絕及驗證未通過。DOM 測試使用本機 Chromium（需已安裝 Playwright 瀏覽器）：

```bash
.venv/bin/python -m unittest discover -p 'test_*.py' -v
```

## 介面分析

以下為實際表單的 method/action 與當次瀏覽器可見流程。共同前綴為 `/tra-tip-web/tip/tip001/`：

| 步驟 | 介面 | 行為 |
|---|---|---|
| 訂票首頁 | GET tip123/query | 載入表單與當次狀態 |
| 車次查詢 | POST tip123/queryTrain | 回傳無票或可選車次 |
| 選車訂位 | POST tip123/bookingTicket | **建立訂位**，不是只讀查詢 |
| 訂位成功／票種 | tip115/booking/modify | 顯示成功、訂票代碼、座位、付款期限 |
| 確認全票 | POST tip115/booking/updateTicket | 已實際提交並到付款方式頁 |
| 付款方式 | GET tip115/booking/discount | 選 ONSITE：車站窗口／超商付款 |
| 確認取票方式 | POST tip115/booking/updateDiscount | 已實際提交，不進行付款 |
| 最終完成頁 | GET tip115/showResult | 確認訂票代碼、全票與尚未付款 |
| 餘票頁 | GET tip119/queryTime | 另一個查詢入口，腳本沒有使用 |
| 餘票查詢 | POST tip119/search | 腳本沒有呼叫 |

訂票首頁主要欄位：
- custIdTypeEnum、pid、tripType=ONEWAY、orderType=BY_TIME。
- ticketOrderParamList[0].startStation=3360-彰化、endStation=1210-新竹 或 1000-臺北（同前綴）。
- rideDate、startOrEndTime=true、startTime、endTime、normalQty=1、chgSeat、seatPref。
- trainTypeList：11 自強3000、1 太魯閣、2 普悠瑪、3 自強、4 莒光、5 復興。

選車頁：selectLoc[0] 決定當次結果中的車次，值應使用當頁提供的值，不能自行拼造。
表單有 _csrf、completeToken；選車頁另有 action-token、action-name，網站會執行 reCAPTCHA。
腳本透過正常瀏覽器操作保留動態狀態，未重播固定 token 或繞過驗證。

無票現場訊息位於 #alertInfo、.search-trip-mag；成功依「訂票成功」加「訂票代碼」判定。
Bootstrap 按鈕點外層 label；車次選中會更改 row 的文字，所以使用穩定控制項 ID。

`d` 輸出 tra_api_schema.json 只記 method、path、欄位名稱、status；不記欄位值、Cookie、token 或回應本文。
